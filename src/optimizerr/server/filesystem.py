from __future__ import annotations

import asyncio
import logging
import os
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import TypeVar

from optimizerr.server.state import FileStat
from optimizerr.shared.media import is_video_file

log = logging.getLogger(f"optimizerr.{__name__}")

T = TypeVar("T")

# Fallback publication (filesystems without hard links) claims the name with
# an exclusive placeholder carrying this attempt's token, so a leftover
# placeholder can be verified as ours before it is removed or overwritten.
PLACEHOLDER_PREFIX = "optimizerr-placeholder:"
_PLACEHOLDER_RE = re.compile(rb"^optimizerr-placeholder:[0-9a-fA-F]{32}$")
PLACEHOLDER_MAX_BYTES = len(PLACEHOLDER_PREFIX) + 32


class PendingFileUnavailableError(Exception):
    """The pending result file is missing or shorter than the write offset."""


def now_epoch() -> float:
    return time.time()


def as_utc(epoch: float | None) -> datetime | None:
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, tz=timezone.utc)


def read_source_chunk(path: Path, offset: int, length: int) -> bytes:
    with path.open("rb") as handle:
        handle.seek(offset)
        return handle.read(length)


def run_blocking(func: Callable[..., T], *args: object) -> asyncio.Future[T]:
    """Run a blocking call in a thread; wait for it even if the caller is cancelled.

    A write or rename already running in a worker thread cannot be interrupted.
    Cleanup code that unlinks files must not race it, so cancellation waits for
    the thread to finish before propagating.
    """
    loop = asyncio.get_running_loop()
    return loop.run_in_executor(None, func, *args)


async def await_blocking(func: Callable[..., T], *args: object) -> T:
    future = run_blocking(func, *args)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(future)
        except BaseException:
            pass
        raise


def write_pending_chunk(path: Path, offset: int, data: bytes) -> None:
    """Write one verified chunk and fsync it.

    The parent directory and file are only created at offset 0. Later writes
    never create a gap: a missing or too-short pending file raises
    PendingFileUnavailableError so the caller can recompute a safe resume point.
    """
    if offset == 0:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = path.open("w+b")
    else:
        try:
            handle = path.open("r+b")
        except FileNotFoundError as exc:
            raise PendingFileUnavailableError(str(path)) from exc
    with handle:
        handle.seek(0, os.SEEK_END)
        size = handle.tell()
        if size < offset:
            raise PendingFileUnavailableError(
                f"{path} has {size} bytes but offset is {offset}"
            )
        handle.seek(offset)
        handle.truncate(offset)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def stat_file(path: Path) -> FileStat | None:
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return FileStat(size=st.st_size, mtime_ns=st.st_mtime_ns)


def path_is_missing(path: Path) -> bool:
    """True only when the path definitely does not exist (not on other errors)."""
    try:
        path.stat()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return False


def safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning(f"Failed to remove {path}: {exc}")


def _placeholder_token(attempt_id: str) -> bytes:
    return f"{PLACEHOLDER_PREFIX}{attempt_id}".encode("ascii")


def is_publish_placeholder(path: Path) -> bool:
    """True when the file is one of our publication placeholders."""
    try:
        if path.stat().st_size > PLACEHOLDER_MAX_BYTES:
            return False
        with path.open("rb") as handle:
            data = handle.read(PLACEHOLDER_MAX_BYTES + 1)
    except OSError:
        return False
    return _PLACEHOLDER_RE.fullmatch(data) is not None


def _remove_placeholder_if_present(target: Path) -> bool:
    """Remove a verified leftover placeholder. Returns True if target was one."""
    if not is_publish_placeholder(target):
        return False
    try:
        target.unlink()
    except FileNotFoundError:
        return True
    except OSError:
        return False
    return True


def _remove_owned_placeholder(target: Path, attempt_id: str) -> None:
    """Remove target only when it still holds this attempt's placeholder token."""
    token = _placeholder_token(attempt_id)
    try:
        if target.stat().st_size != len(token):
            return
        with target.open("rb") as handle:
            if handle.read(len(token) + 1) != token:
                return
        target.unlink()
    except OSError:
        pass


def _write_placeholder_exclusive(target: Path, attempt_id: str) -> None:
    token = _placeholder_token(attempt_id)
    with open(target, "xb") as handle:
        handle.write(token)
        handle.flush()
        os.fsync(handle.fileno())


def publish_no_overwrite(pending: Path, target: Path, attempt_id: str) -> None:
    """Move pending to target without replacing anything foreign.

    Raises FileExistsError when a non-placeholder file is already there.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Windows rename refuses to replace an existing destination.
        try:
            os.rename(pending, target)
            return
        except FileExistsError:
            if not _remove_placeholder_if_present(target):
                raise
            os.rename(pending, target)
            return
    try:
        os.link(pending, target)
    except FileExistsError:
        if not _remove_placeholder_if_present(target):
            raise
        try:
            os.link(pending, target)
        except FileExistsError:
            raise
        except OSError:
            pass
        else:
            pending.unlink()
            return
    except OSError:
        pass
    else:
        pending.unlink()
        return
    # Hard links are unsupported on some network/FUSE mounts: claim the name
    # exclusively with our placeholder, then replace our own placeholder.
    try:
        _write_placeholder_exclusive(target, attempt_id)
    except FileExistsError:
        if not _remove_placeholder_if_present(target):
            raise
        _write_placeholder_exclusive(target, attempt_id)
    try:
        os.replace(pending, target)
    except BaseException:
        _remove_owned_placeholder(target, attempt_id)
        raise


def output_root_available(output_dir: Path | None) -> bool:
    """True when the output directory is configured and is an accessible directory.

    Deep mount detection is intentionally not attempted: access to the share is
    the operator's responsibility.
    """
    if output_dir is None:
        return False
    try:
        return output_dir.is_dir()
    except OSError:
        return False


def path_is_within(path: Path, root: Path) -> bool:
    """Lexical containment check (no filesystem access)."""
    try:
        return os.path.commonpath(
            [os.path.normcase(os.path.normpath(str(path))),
             os.path.normcase(os.path.normpath(str(root)))]
        ) == os.path.normcase(os.path.normpath(str(root)))
    except ValueError:
        return False


def inspect_output_path(path: Path) -> str:
    """Classify a target path as "missing", "placeholder" or "file"."""
    try:
        if not path.is_file():
            return "missing"
    except OSError:
        return "missing"
    if is_publish_placeholder(path):
        return "placeholder"
    return "file"


def library_root_available(library: Path) -> bool:
    """True when the library root exists, is readable and has at least one entry.

    Used as a mount guard: an unmounted share looks like an empty directory,
    and treating that as "all files deleted" would cancel and drop every job.
    """
    try:
        if not library.is_dir():
            return False
        next(library.iterdir())
    except StopIteration:
        return False
    except OSError:
        return False
    return True


def walk_videos(library: Path) -> list[tuple[Path, FileStat]]:
    found: list[tuple[Path, FileStat]] = []
    try:
        paths = list(library.rglob("*"))
    except OSError as exc:
        log.error(f"Failed to scan source directory {library}: {exc}")
        return found
    for path in paths:
        try:
            if not path.is_file():
                continue
            if not is_video_file(path):
                continue
            st = path.stat()
        except OSError as exc:
            log.warning(f"Failed to inspect {path}: {exc}")
            continue
        found.append((path, FileStat(size=st.st_size, mtime_ns=st.st_mtime_ns)))
    return found
