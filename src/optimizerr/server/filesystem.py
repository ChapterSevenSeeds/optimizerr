from __future__ import annotations

import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from optimizerr.server.state import FileStat
from optimizerr.shared.media import is_video_file

log = logging.getLogger(f"optimizerr.{__name__}")

# Written into a configured output directory so an unmounted share (missing
# marker) can be told apart from the user deleting every optimized file.
OUTPUT_MARKER_NAME = ".optimizerr-output"
OUTPUT_MARKER_TEXT = "Optimizerr output directory marker. Do not delete.\n"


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


def write_pending_chunk(path: Path, offset: int, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "r+b" if path.exists() else "w+b"
    with path.open(mode) as handle:
        handle.seek(offset)
        handle.truncate(offset)
        handle.write(data)
        handle.flush()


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


def publish_no_overwrite(pending: Path, target: Path) -> None:
    """Move pending to target without replacing anything.

    Raises FileExistsError when target already exists.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # Windows rename refuses to replace an existing destination.
        os.rename(pending, target)
        return
    try:
        os.link(pending, target)
    except FileExistsError:
        raise
    except OSError:
        pass
    else:
        pending.unlink()
        return
    # Hard links are unsupported on some network/FUSE mounts: claim the name
    # exclusively, then replace our own placeholder.
    with open(target, "xb"):
        pass
    os.replace(pending, target)


def write_output_marker(output_dir: Path) -> None:
    marker = output_dir / OUTPUT_MARKER_NAME
    if marker.is_file():
        return
    marker.write_text(OUTPUT_MARKER_TEXT, encoding="utf-8")


def output_root_available(output_dir: Path | None) -> bool:
    """True when the output directory exists and its marker is readable."""
    if output_dir is None:
        return False
    try:
        if not output_dir.is_dir():
            return False
        (output_dir / OUTPUT_MARKER_NAME).read_bytes()
    except OSError:
        return False
    return True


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
