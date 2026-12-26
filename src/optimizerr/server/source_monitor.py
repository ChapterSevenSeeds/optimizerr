from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sqlalchemy import select

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_JOB_STATES, Job, MediaFile
from optimizerr.server.filesystem import now_epoch, safe_unlink, stat_file, walk_videos
from optimizerr.server.job_lifecycle import JobLifecycle
from optimizerr.server.state import FileStat, RuntimeState
from optimizerr.shared.media import (
    MediaProbeInfo,
    canonical_output_path,
    has_same_stem_video_sibling,
    output_candidates,
    pending_path_for,
    probe_media_file,
)

log = logging.getLogger(f"optimizerr.{__name__}")


class SourceMonitor:
    """Single owner of source-file stat checks.

    One loop schedules both full library scans and faster active/queued source
    watches. On a scan tick the full walk covers active files too, so the watch
    pass is not repeated for the same tick. Between scans only active/queued
    job sources are checked.
    """

    def __init__(
        self,
        settings: ServerSettings,
        db: DatabaseManager,
        state: RuntimeState,
        job_lifecycle: JobLifecycle,
    ) -> None:
        self.settings = settings
        self.db = db
        self.state = state
        self.job_lifecycle = job_lifecycle
        self._logged_conflicts: set[tuple[str, str, int, int, str]] = set()

    async def loop(self) -> None:
        loop = asyncio.get_running_loop()
        next_scan = 0.0
        while not self.state.stopping:
            try:
                now = loop.time()
                if now >= next_scan:
                    await self.scan_once()
                    next_scan = loop.time() + self.settings.scan_interval_seconds
                else:
                    await self.watch_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Source monitoring iteration failed")
            if self.state.stopping:
                return
            now = loop.time()
            delay = min(
                self.settings.source_watch_interval_seconds,
                max(0.0, next_scan - now),
            )
            await asyncio.sleep(delay)

    async def scan_once(self) -> int:
        queued = 0
        for library in self.settings.libraries:
            entries = await asyncio.to_thread(walk_videos, library)
            for path, stat in entries:
                if self.state.stopping:
                    return queued
                try:
                    relative_path = path.relative_to(library).as_posix()
                except ValueError:
                    continue
                async with self.db.session() as session:
                    row = (
                        await session.execute(
                            select(MediaFile).where(
                                MediaFile.library_name == library.name,
                                MediaFile.relative_path == relative_path,
                            )
                        )
                    ).scalar_one_or_none()
                if row is not None:
                    if row.size_bytes == stat.size and row.mtime_ns == stat.mtime_ns:
                        continue
                    await self.job_lifecycle.handle_file_changed(row.id, stat)
                    continue
                created, was_queued = await self._handle_new_file(
                    library, path, relative_path, stat
                )
                if created and was_queued:
                    queued += 1
        log.info(f"Scan complete, queued {queued} new video files")
        return queued

    async def watch_once(self) -> None:
        """Check only active and queued job sources for changes or deletion."""
        async with self.db.session() as session:
            rows = (
                await session.execute(
                    select(
                        Job.id,
                        MediaFile.id,
                        MediaFile.source_path,
                        MediaFile.size_bytes,
                        MediaFile.mtime_ns,
                    )
                    .join(MediaFile, Job.file_id == MediaFile.id)
                    .where(Job.state.in_(("queued", *ACTIVE_JOB_STATES)))
                )
            ).all()
        for _job_id, file_id, source_path, size_bytes, mtime_ns in rows:
            if self.state.stopping:
                return
            try:
                stat = await asyncio.to_thread(stat_file, Path(source_path))
            except OSError:
                continue
            if stat is None:
                await self.job_lifecycle.handle_file_missing(file_id)
                continue
            if stat.size != size_bytes or stat.mtime_ns != mtime_ns:
                await self.job_lifecycle.handle_file_changed(file_id, stat)

    def _log_conflict(
        self, source: Path, output_path: Path, stat: FileStat, reason: str
    ) -> None:
        key = (str(source), str(output_path), stat.size, stat.mtime_ns, reason)
        if key in self._logged_conflicts:
            return
        self._logged_conflicts.add(key)
        log.error(f"Skipping {source}: {reason}: {output_path}")

    async def _output_path_taken(self, output_path: Path) -> bool:
        async with self.db.session() as session:
            existing = (
                await session.execute(
                    select(MediaFile.id).where(MediaFile.output_path == str(output_path))
                )
            ).first()
            return existing is not None

    async def _handle_new_file(
        self,
        library: Path,
        source: Path,
        relative_path: str,
        stat: FileStat,
    ) -> tuple[bool, bool]:
        candidates = output_candidates(self.settings.output_dir, library, source)
        output_path = candidates[0]
        legacy_candidates = candidates[1:]
        sibling = await asyncio.to_thread(has_same_stem_video_sibling, source)

        def _inspect_outputs() -> tuple[bool, bool, Path | None]:
            canonical_exists = output_path.is_file()
            canonical_newer = False
            if canonical_exists:
                try:
                    canonical_newer = output_path.stat().st_mtime_ns > stat.mtime_ns
                except OSError:
                    canonical_exists = False
            legacy_newer: Path | None = None
            for candidate in legacy_candidates:
                try:
                    if candidate.is_file() and candidate.stat().st_mtime_ns > stat.mtime_ns:
                        legacy_newer = candidate
                        break
                except OSError:
                    continue
            return canonical_exists, canonical_newer, legacy_newer

        canonical_exists, canonical_newer, legacy_newer = await asyncio.to_thread(
            _inspect_outputs
        )
        if canonical_exists:
            if sibling:
                self._log_conflict(
                    source,
                    output_path,
                    stat,
                    "good output path already exists and a same-stem source is also present",
                )
                return False, False
            if not canonical_newer:
                self._log_conflict(
                    source, output_path, stat, "good output path already exists"
                )
                return False, False
            existing_output: Path | None = output_path
        else:
            existing_output = legacy_newer

        if await self._output_path_taken(output_path):
            self._log_conflict(
                source, output_path, stat, "output path is already assigned to another source"
            )
            return False, False

        probe: MediaProbeInfo | None = None
        probe_error: str | None = None
        if existing_output is None:
            try:
                probe = await asyncio.to_thread(probe_media_file, source)
            except Exception as exc:
                probe_error = str(exc)

        current_stat = await asyncio.to_thread(stat_file, source)
        if current_stat != stat:
            # Changed while probing; let the normal change path resettle it.
            return False, False

        created_file_id: int | None = None
        queued = False
        conflict = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                existing = (
                    await session.execute(
                        select(MediaFile).where(
                            MediaFile.library_name == library.name,
                            MediaFile.relative_path == relative_path,
                        )
                    )
                ).scalar_one_or_none()
                if existing is not None:
                    return False, False
                taken = (
                    await session.execute(
                        select(MediaFile.id).where(MediaFile.output_path == str(output_path))
                    )
                ).first()
                if taken is not None:
                    conflict = True
                else:
                    safe_unlink(pending_path_for(output_path))
                    media = MediaFile(
                        library_name=library.name,
                        relative_path=relative_path,
                        source_path=str(source),
                        size_bytes=stat.size,
                        mtime_ns=stat.mtime_ns,
                        duration_seconds=probe.duration_seconds if probe is not None else 0.0,
                        is_hdr=probe.is_hdr if probe is not None else False,
                        is_4k=probe.is_4k_or_higher if probe is not None else True,
                        output_path=str(output_path),
                    )
                    session.add(media)
                    await session.flush()
                    created_file_id = media.id
                    now = now_epoch()
                    if existing_output is None:
                        if probe is None:
                            # Broken/unreadable media: queue a probe retry which will
                            # fail the job once the retry budget is exhausted.
                            error = f"Failed to probe media: {probe_error}"
                            retry_at = (
                                now + self.settings.scan_interval_seconds
                                if self.settings.max_processing_tries > 1
                                else None
                            )
                            session.add(
                                Job(
                                    file_id=media.id,
                                    state="failed",
                                    processing_tries=1,
                                    error_string=error,
                                    next_retry_at_epoch=retry_at,
                                    settle_until_epoch=0.0,
                                    needs_probe=True,
                                    created_at_epoch=now,
                                    updated_at_epoch=now,
                                )
                            )
                        elif probe.is_4k_or_higher:
                            session.add(
                                Job(
                                    file_id=media.id,
                                    state="queued",
                                    processing_tries=0,
                                    settle_until_epoch=0.0,
                                    needs_probe=False,
                                    created_at_epoch=now,
                                    updated_at_epoch=now,
                                )
                            )
                            queued = True
                    await session.commit()
        if conflict:
            self._log_conflict(
                source,
                output_path,
                stat,
                "output path is already assigned to another source",
            )
            return False, False
        self.state.touch()
        return created_file_id is not None, queued
