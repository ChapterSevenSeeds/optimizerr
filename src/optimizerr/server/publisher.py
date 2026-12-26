from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_ATTEMPT_STATES, Attempt, Job, MediaFile
from optimizerr.server.filesystem import now_epoch, stat_file
from optimizerr.server.job_lifecycle import JobLifecycle
from optimizerr.server.notifications import NotificationService
from optimizerr.server.state import AttemptInfo, FileStat, RuntimeState, WorkerJobFailed
from optimizerr.server.worker_pool import WorkerPool

log = logging.getLogger(f"optimizerr.{__name__}")


class ResultPublisher:
    """Validates the source one last time and atomically publishes a downloaded result."""

    def __init__(
        self,
        db: DatabaseManager,
        state: RuntimeState,
        worker_pool: WorkerPool,
        job_lifecycle: JobLifecycle,
        notifications: NotificationService,
    ) -> None:
        self.db = db
        self.state = state
        self.worker_pool = worker_pool
        self.job_lifecycle = job_lifecycle
        self.notifications = notifications

    async def publish(
        self, info: AttemptInfo, result_size: int, pending_path: Path
    ) -> None:
        changed_stat: FileStat | None = None
        missing = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                attempt = await session.get(Attempt, info.attempt_id)
                job = await session.get(Job, info.job_id)
                media = await session.get(MediaFile, info.file_id)
                if (
                    attempt is None
                    or job is None
                    or media is None
                    or attempt.state not in ACTIVE_ATTEMPT_STATES
                    or job.current_attempt_id != info.attempt_id
                ):
                    return
                try:
                    stat = await asyncio.to_thread(stat_file, info.source_path)
                except OSError:
                    stat = FileStat(size=media.size_bytes, mtime_ns=media.mtime_ns)
                if stat is None:
                    missing = True
                elif stat.size != media.size_bytes or stat.mtime_ns != media.mtime_ns:
                    changed_stat = stat
                else:
                    if not pending_path.is_file() or pending_path.stat().st_size != result_size:
                        raise WorkerJobFailed(
                            f"Incomplete result copy: expected {result_size} bytes"
                        )
                    info.output_path.parent.mkdir(parents=True, exist_ok=True)
                    await asyncio.to_thread(pending_path.replace, info.output_path)
                    attempt.state = "finished"
                    attempt.ended_at_epoch = now_epoch()
                    job.state = "finished"
                    job.error_string = None
                    job.next_retry_at_epoch = None
                    job.current_attempt_id = None
                    job.worker_id = info.worker_id
                    job.updated_at_epoch = now_epoch()
                    await session.commit()
                    self.state.progress.pop(info.job_id, None)
                    self.state.touch()
                    log.info(f"Finished optimizing {info.source_path} -> {info.output_path}")
                    self.notifications.notify(
                        "Optimization finished",
                        f"Finished optimizing {info.source_path} to {info.output_path}",
                    )
        if missing:
            await self.job_lifecycle.handle_file_missing(info.file_id)
            return
        if changed_stat is not None:
            await self.job_lifecycle.handle_file_changed(info.file_id, changed_stat)
            return
        if not self.state.stopping:
            await self.worker_pool.delete_job(info.worker_id, info.attempt_id)
