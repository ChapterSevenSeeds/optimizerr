from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sqlalchemy import select

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_JOB_STATES, Job, Library, MediaFile
from optimizerr.server.filesystem import (
    library_root_available,
    path_is_missing,
    walk_videos,
)
from optimizerr.server.job_manager import JobManager
from optimizerr.server.state import FileStat, RuntimeState
from optimizerr.server.storage import LibraryInfo, StorageConfig

log = logging.getLogger(f"optimizerr.{__name__}")


class FileScanner:
    """Single owner of the `media_files` table (file facts only, no job logic).

    On a scan tick it walks every library and records new, changed, deleted and
    reappearing files by updating their revision. Between scans it only re-stats
    sources of jobs that are still in flight so changes cancel quickly. Every
    revision bump wakes the JobManager, which turns it into job state.
    """

    def __init__(
        self,
        settings: ServerSettings,
        db: DatabaseManager,
        state: RuntimeState,
        storage: StorageConfig,
        jobs: JobManager,
    ) -> None:
        self.settings = settings
        self.db = db
        self.state = state
        self.storage = storage
        self.jobs = jobs
        self._wakeup = asyncio.Event()
        self._scan_requested = False

    def request_scan(self) -> None:
        """Ask the loop to run a full scan immediately (e.g. a library was added)."""
        self._scan_requested = True
        self._wakeup.set()

    async def loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_scan = 0.0
        while not self.state.stopping:
            try:
                if self._scan_requested or loop.time() >= next_scan:
                    self._scan_requested = False
                    await self.scan_once()
                    next_scan = loop.time() + self.settings.scan_interval_seconds
                else:
                    await self.watch_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("File scanner iteration failed")
            if self.state.stopping:
                return
            delay = min(
                self.settings.source_watch_interval_seconds,
                max(0.0, next_scan - loop.time()),
            )
            if delay <= 0:
                continue
            try:
                await asyncio.wait_for(self._wakeup.wait(), timeout=delay)
            except asyncio.TimeoutError:
                pass
            self._wakeup.clear()

    async def scan_once(self) -> int:
        """Walk all libraries. Returns the number of file revisions recorded."""
        changed = 0
        for library in list(self.storage.libraries.values()):
            if self.state.stopping:
                return changed
            root = library.path
            if not await asyncio.to_thread(library_root_available, root):
                # Mount guard: an unavailable root must not look like "all files deleted".
                log.error(
                    f"Library {root} is missing, unreadable or empty; skipping it this scan"
                )
                continue
            entries = await asyncio.to_thread(walk_videos, root)
            seen: dict[str, tuple[Path, FileStat]] = {}
            for path, stat in entries:
                try:
                    relative_path = path.relative_to(root).as_posix()
                except ValueError:
                    continue
                seen[relative_path] = (path, stat)
            changed += await self._apply_seen(library, seen)
            changed += await self._record_missing(library, set(seen))
        requeued = await self.jobs.requeue_deleted_outputs()
        if requeued:
            changed += requeued
        if changed:
            log.info(f"Scan complete, recorded {changed} file change(s)")
            self.jobs.wake()
        else:
            log.info("Scan complete, no file changes")
        return changed

    async def _apply_seen(
        self, library: LibraryInfo, seen: dict[str, tuple[Path, FileStat]]
    ) -> int:
        """Compare one library's walk with its rows and write only the differences."""
        async with self.db.session() as session:
            known = (
                await session.execute(
                    select(
                        MediaFile.id,
                        MediaFile.relative_path,
                        MediaFile.size_bytes,
                        MediaFile.mtime_ns,
                        MediaFile.deleted_at_epoch,
                    ).where(MediaFile.library_id == library.id)
                )
            ).all()
        known_by_path = {row.relative_path: row for row in known}
        changes: list[tuple[str, Path, FileStat, int | None]] = []
        for relative_path, (path, stat) in seen.items():
            row = known_by_path.get(relative_path)
            if row is None:
                changes.append((relative_path, path, stat, None))
            elif (
                row.deleted_at_epoch is not None
                or row.size_bytes != stat.size
                or row.mtime_ns != stat.mtime_ns
            ):
                changes.append((relative_path, path, stat, row.id))
        if not changes:
            return 0
        count = 0
        async with self.state.state_lock:
            async with self.db.session() as session:
                # The library (and its rows) may have been removed since the read.
                if await session.get(Library, library.id) is None:
                    return 0
                for relative_path, path, stat, file_id in changes:
                    row = (
                        await session.get(MediaFile, file_id)
                        if file_id is not None
                        else None
                    )
                    if row is None:
                        row = (
                            await session.execute(
                                select(MediaFile).where(
                                    MediaFile.library_id == library.id,
                                    MediaFile.relative_path == relative_path,
                                )
                            )
                        ).scalar_one_or_none()
                    if row is None:
                        session.add(
                            MediaFile(
                                library_id=library.id,
                                relative_path=relative_path,
                                source_path=str(path),
                                size_bytes=stat.size,
                                mtime_ns=stat.mtime_ns,
                                revision=1,
                                handled_revision=0,
                                deleted_at_epoch=None,
                            )
                        )
                        count += 1
                        continue
                    if (
                        row.deleted_at_epoch is None
                        and row.size_bytes == stat.size
                        and row.mtime_ns == stat.mtime_ns
                    ):
                        # The watcher already recorded this change.
                        continue
                    row.source_path = str(path)
                    row.size_bytes = stat.size
                    row.mtime_ns = stat.mtime_ns
                    row.revision += 1
                    row.deleted_at_epoch = None
                    count += 1
                if count:
                    await session.commit()
        return count

    async def _record_missing(self, library: LibraryInfo, seen: set[str]) -> int:
        async with self.db.session() as session:
            known = (
                await session.execute(
                    select(
                        MediaFile.id,
                        MediaFile.relative_path,
                        MediaFile.source_path,
                    ).where(
                        MediaFile.library_id == library.id,
                        MediaFile.deleted_at_epoch.is_(None),
                    )
                )
            ).all()
        missing = [
            (file_id, source_path)
            for file_id, relative_path, source_path in known
            if relative_path not in seen
        ]
        if not missing:
            return 0

        def _confirm_missing() -> list[int]:
            return [
                file_id
                for file_id, source_path in missing
                if path_is_missing(Path(source_path))
            ]

        confirmed = await asyncio.to_thread(_confirm_missing)
        changed = 0
        for file_id in confirmed:
            if self.state.stopping:
                return changed
            if await self.jobs.record_file_deleted(file_id) == "deleted":
                changed += 1
        return changed

    async def watch_once(self) -> None:
        """Re-stat only sources of jobs that are still in flight."""
        async with self.db.session() as session:
            rows = (
                await session.execute(
                    select(
                        MediaFile.id,
                        MediaFile.source_path,
                        MediaFile.size_bytes,
                        MediaFile.mtime_ns,
                    )
                    .join(Job, Job.file_id == MediaFile.id)
                    .where(
                        MediaFile.deleted_at_epoch.is_(None),
                        Job.state.in_(("pending", "queued", *ACTIVE_JOB_STATES)),
                    )
                    .distinct()
                )
            ).all()
        if not rows:
            return

        def _restat() -> list[tuple[int, str, FileStat | None]]:
            results: list[tuple[int, str, FileStat | None]] = []
            for file_id, source_path, _size, _mtime in rows:
                try:
                    st = Path(source_path).stat()
                except FileNotFoundError:
                    results.append((file_id, "missing", None))
                except OSError:
                    results.append((file_id, "error", None))
                else:
                    results.append(
                        (file_id, "ok", FileStat(size=st.st_size, mtime_ns=st.st_mtime_ns))
                    )
            return results

        results = await asyncio.to_thread(_restat)
        known = {row.id: (row.size_bytes, row.mtime_ns) for row in rows}
        for file_id, status, stat in results:
            if self.state.stopping:
                return
            if status == "missing":
                # check_file applies the mount guard before marking it deleted.
                await self.jobs.check_file(file_id)
            elif status == "ok" and stat is not None:
                size, mtime_ns = known[file_id]
                if stat.size != size or stat.mtime_ns != mtime_ns:
                    await self.jobs.record_file_stat(file_id, stat)
