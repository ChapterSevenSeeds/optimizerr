from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from pathlib import Path

from optimizerr.server.state import FileStat
from optimizerr.shared.media import is_video_file

log = logging.getLogger(f"optimizerr.{__name__}")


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


def safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning(f"Failed to remove {path}: {exc}")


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
