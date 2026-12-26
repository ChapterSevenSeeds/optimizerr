from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sqlalchemy import select

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_JOB_STATES, Job, MediaFile
from optimizerr.server.filesystem import (
    library_root_available,
    now_epoch,
    stat_file,
    walk_videos,
)
from optimizerr.server.job_manager import JobManager
from optimizerr.server.state import FileStat, RuntimeState
from optimizerr.shared.media import canonical_output_path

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
        jobs: JobManager,
    ) -> None:
        self.settings = settings
        self.db = db
        self.state = state
        self.jobs = jobs

    async def loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_scan = 0.0
        while not self.state.stopping:
            try:
                if loop.time() >= next_scan:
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
            await asyncio.sleep(delay)

    async def scan_once(self) -> int:
        """Walk all libraries. Returns the number of file revisions recorded."""
        changed = 0
        for library in self.settings.libraries:
            if self.state.stopping:
                return changed
            if not await asyncio.to_thread(library_root_available, library):
                # Mount guard: an unavailable root must not look like "all files deleted".
                log.error(
                    f"Library {library} is missing, unreadable or empty; skipping it this scan"
                )
                continue
            entries = await asyncio.to_thread(walk_videos, library)
            seen: set[str] = set()
            for path, stat in entries:
                if self.state.stopping:
                    return changed
                try:
                    relative_path = path.relative_to(library).as_posix()
                except ValueError:
                    continue
                seen.add(relative_path)
                if await self._record_seen(library, path, relative_path, stat):
                    changed += 1
            changed += await self._record_missing(library, seen)
        if changed:
            log.info(f"Scan complete, recorded {changed} file change(s)")
            self.jobs.wake()
        else:
            log.info("Scan complete, no file changes")
        return changed

    async def _record_seen(
        self, library: Path, path: Path, relative_path: str, stat: FileStat
    ) -> bool:
        async with self.state.state_lock:
            async with self.db.session() as session:
                row = (
                    await session.execute(
                        select(MediaFile).where(
                            MediaFile.library_name == library.name,
                            MediaFile.relative_path == relative_path,
                        )
                    )
                ).scalar_one_or_none()
                if row is None:
                    session.add(
                        MediaFile(
                            library_name=library.name,
                            relative_path=relative_path,
                            source_path=str(path),
                            size_bytes=stat.size,
                            mtime_ns=stat.mtime_ns,
                            revision=1,
                            handled_revision=0,
                            deleted_at_epoch=None,
                        )
                    )
                    await session.commit()
                    return True
                same_file = row.size_bytes == stat.size and row.mtime_ns == stat.mtime_ns
                if same_file and row.deleted_at_epoch is None:
                    return False
                row.source_path = str(path)
                row.size_bytes = stat.size
                row.mtime_ns = stat.mtime_ns
                row.revision += 1
                row.deleted_at_epoch = None
                await session.commit()
                return True

    async def _record_missing(self, library: Path, seen: set[str]) -> int:
        async with self.db.session() as session:
            known = (
                await session.execute(
                    select(MediaFile.id, MediaFile.relative_path).where(
                        MediaFile.library_name == library.name,
                        MediaFile.deleted_at_epoch.is_(None),
                    )
                )
            ).all()
        missing = [(file_id, rel) for file_id, rel in known if rel not in seen]
        changed = 0
        for file_id, _relative_path in missing:
            if self.state.stopping:
                return changed
            # Confirm with a direct stat: an unreadable subdirectory or a
            # transient walk error must not be treated as deletion.
            async with self.db.session() as session:
                row = await session.get(MediaFile, file_id)
                source_path = row.source_path if row is not None else None
            if source_path is None:
                continue
            try:
                stat = await asyncio.to_thread(stat_file, Path(source_path))
            except OSError:
                continue
            if stat is not None:
                continue
            if await self.jobs.record_file_deleted(file_id):
                changed += 1
        return changed

    async def watch_once(self) -> None:
        """Re-stat only sources of jobs that are still in flight."""
        async with self.db.session() as session:
            rows = (
                await session.execute(
                    select(MediaFile.id)
                    .join(Job, Job.file_id == MediaFile.id)
                    .where(
                        MediaFile.deleted_at_epoch.is_(None),
                        Job.state.in_(("pending", "queued", *ACTIVE_JOB_STATES)),
                    )
                    .distinct()
                )
            ).scalars().all()
        for file_id in rows:
            if self.state.stopping:
                return
            await self.jobs.check_file(file_id)
