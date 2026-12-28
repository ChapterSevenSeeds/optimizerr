from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Any

from sqlalchemy import insert, select

from optimizerr.db import DatabaseManager, Library, MediaFile
from optimizerr.server.live import LiveUpdates
from optimizerr.server.media_files import BOTTOM_OF_QUEUE
from optimizerr.server.worker_pool import WorkerPool

log = logging.getLogger(f"optimizerr.{__name__}")

VIDEO_EXTENSIONS = frozenset(
    ".3gp .asf .avi .divx .f4v .flv .m2ts .m4v .mk3d .mks .mkv .mov .mp4 .mpeg .mpg .mts "
    ".ogm .ogv .ts .vob .webm .wmv".split()
)


class Scanner:
    """Keeps the media_files table in sync with the libraries and queues new files."""

    def __init__(self, db: DatabaseManager, live: LiveUpdates, pool: WorkerPool) -> None:
        self.db = db
        self.live = live
        self.pool = pool
        self._scan_requested = asyncio.Event()

    def request_scan(self) -> None:
        self._scan_requested.set()

    async def run(self) -> None:
        while True:
            self._scan_requested.clear()
            try:
                await self.scan()
            except Exception:
                log.exception("Scan failed")
            settings = await self.db.app_settings()
            try:
                async with asyncio.timeout(settings.scan_interval_seconds):
                    await self._scan_requested.wait()
            except TimeoutError:
                pass

    async def scan(self) -> None:
        for library in await self._available_libraries():
            try:
                found = await asyncio.to_thread(find_videos, Path(library.path))
            except OSError as exc:
                log.warning(f"Could not read library {library.name}: {exc}")
                continue
            await self._save(library, found)
        # There may be new files, or a library or the output directory may have come back.
        self.pool.wake()
        self.live.changed("libraries", "settings")

    async def _available_libraries(self) -> list[Library]:
        async with self.db.session() as session:
            libraries = (await session.scalars(select(Library))).all()
        return [lib for lib in libraries if await asyncio.to_thread(lib.is_available)]

    async def _save(self, library: Library, found: dict[str, tuple[int, int]]) -> None:
        new: list[dict[str, Any]] = []
        outdated: set[int] = set()
        async with self.db.session() as session:
            query = select(MediaFile).where(MediaFile.library_id == library.id)
            known = {file.relative_path: file for file in await session.scalars(query)}
            bottom = (await session.execute(select(BOTTOM_OF_QUEUE))).scalar_one()
            for position, (relative_path, version) in enumerate(found.items(), start=bottom):
                size_bytes, mtime_ns = version
                file = known.pop(relative_path, None)
                values = {
                    "size_bytes": size_bytes,
                    "mtime_ns": mtime_ns,
                    "status": "queued",
                    "error": None,
                    "updated_at": time.time(),
                    "queue_position": position,
                    "needs_settle": True,
                    "processing_seconds": None,
                }
                if file is None:
                    new.append({"library_id": library.id, "relative_path": relative_path, **values})
                elif (file.size_bytes, file.mtime_ns) != (size_bytes, mtime_ns):
                    outdated.add(file.id)
                    for name, value in values.items():
                        setattr(file, name, value)
            for deleted in known.values():
                outdated.add(deleted.id)
                await session.delete(deleted)
            if new:
                await session.execute(insert(MediaFile), new)
            await session.commit()
        await self.pool.stop_flows(lambda file: file.id in outdated)
        self.live.changed("files")


def find_videos(root: Path) -> dict[str, tuple[int, int]]:
    """Map the relative path of every video to its size and mtime.

    Raises on anything unreadable, so files are never mistaken for deleted ones.
    """

    def fail(error: OSError) -> None:
        raise error

    found: dict[str, tuple[int, int]] = {}
    for directory, _, names in os.walk(root, onerror=fail):
        for name in names:
            path = Path(directory, name)
            if path.suffix.lower() in VIDEO_EXTENSIONS:
                stat = path.stat()
                found[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns)
    return found
