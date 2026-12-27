from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path

from sqlalchemy import select

from optimizerr.db import DatabaseManager, Library, MediaFile
from optimizerr.server.flow import CHECKS
from optimizerr.server.live import LiveUpdates
from optimizerr.server.media_files import MediaFiles
from optimizerr.server.worker_pool import WorkerPool

log = logging.getLogger(f"optimizerr.{__name__}")

VIDEO_EXTENSIONS = frozenset(
    ".3gp .asf .avi .divx .f4v .flv .m2ts .m4v .mk3d .mks .mkv .mov .mp4 .mpeg .mpg .mts "
    ".ogm .ogv .ts .vob .webm .wmv".split()
)


class Scanner:
    """Keeps the media_files table in sync with the libraries and queues new files."""

    def __init__(
        self, db: DatabaseManager, live: LiveUpdates, media_files: MediaFiles, pool: WorkerPool
    ) -> None:
        self.db = db
        self.live = live
        self.media_files = media_files
        self.pool = pool
        self._scan_requested = asyncio.Event()

    def request_scan(self) -> None:
        self._scan_requested.set()

    async def run(self) -> None:
        while True:
            self._scan_requested.clear()
            try:
                await self.scan()
                await self.check_pending_files()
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
        # A library or the output directory may have come back.
        self.pool.wake()
        self.live.changed("libraries", "settings")

    async def _available_libraries(self) -> list[Library]:
        async with self.db.session() as session:
            libraries = (await session.scalars(select(Library))).all()
        return [lib for lib in libraries if await asyncio.to_thread(lib.is_available)]

    async def _save(self, library: Library, found: dict[str, tuple[int, int]]) -> None:
        outdated: set[int] = set()
        async with self.db.session() as session:
            query = select(MediaFile).where(MediaFile.library_id == library.id)
            known = {file.relative_path: file for file in await session.scalars(query)}
            for relative_path, (size_bytes, mtime_ns) in found.items():
                file = known.pop(relative_path, None)
                if file is None:
                    file = MediaFile(library_id=library.id, relative_path=relative_path)
                    session.add(file)
                elif (file.size_bytes, file.mtime_ns) == (size_bytes, mtime_ns):
                    continue
                else:
                    outdated.add(file.id)
                file.size_bytes = size_bytes
                file.mtime_ns = mtime_ns
                file.status = "pending"
                file.error = None
                file.updated_at = time.time()
            for deleted in known.values():
                outdated.add(deleted.id)
                await session.delete(deleted)
            await session.commit()
        await self.pool.stop_flows(lambda file: file.id in outdated)
        self.live.changed("files")

    async def check_pending_files(self) -> None:
        library_ids = [library.id for library in await self._available_libraries()]
        async with self.db.session() as session:
            query = (
                select(MediaFile)
                .where(MediaFile.status == "pending", MediaFile.library_id.in_(library_ids))
                .order_by(MediaFile.id)
            )
            files = (await session.scalars(query)).all()
        if not files:
            return

        # Files that change during this pause are still being copied.
        await asyncio.sleep((await self.db.app_settings()).settle_seconds)
        for file in files:
            try:
                stat = await asyncio.to_thread(file.source.stat)
                if (stat.st_size, stat.st_mtime_ns) != (file.size_bytes, file.mtime_ns):
                    continue  # The next scan picks up the change.
                passed = await asyncio.to_thread(passes_checks, file.source)
            except OSError as exc:
                log.warning(f"Could not read {file.source}: {exc}")
            except Exception as exc:
                await self.media_files.mark_errored(file, exc)
            else:
                status = "queued" if passed else "skipped"
                await self.media_files.change_status(file.id, "pending", status)
                self.pool.wake()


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


def passes_checks(source: Path) -> bool:
    return all(check(source) for check in CHECKS)
