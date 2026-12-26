from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path

from sqlalchemy.orm import selectinload

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import (
    ACTIVE_ATTEMPT_STATES,
    Attempt,
    Job,
    MediaFile,
)
from optimizerr.server.filesystem import now_epoch, safe_unlink, stat_file
from optimizerr.server.notifications import NotificationService
from optimizerr.server.state import AttemptInfo, FileStat, RuntimeState
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.media import pending_path_for

log = logging.getLogger(f"optimizerr.{__name__}")

CancelAction = tuple[asyncio.Task[None] | None, int | None, str]


class JobLifecycle:
    """Database-backed job state transitions shared by scanning, scheduling and attempts."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: ServerSettings,
        state: RuntimeState,
        worker_pool: WorkerPool,
        notifications: NotificationService,
    ) -> None:
        self.db = db
        self.settings = settings
        self.state = state
        self.worker_pool = worker_pool
        self.notifications = notifications

    async def _cancel_attempt_locked(
        self,
        session,
        job: Job,
        attempt_state: str,
        reason: str,
    ) -> CancelAction | None:
        attempt_id = job.current_attempt_id
        job.current_attempt_id = None
        if not attempt_id:
            return None
        attempt = await session.get(Attempt, attempt_id)
        worker_id: int | None = None
        if attempt is not None:
            if attempt.state in ACTIVE_ATTEMPT_STATES:
                attempt.state = attempt_state
                attempt.error_string = reason
                attempt.ended_at_epoch = now_epoch()
            worker_id = attempt.worker_id
        runtime = self.state.active_attempts.pop(attempt_id, None)
        if runtime is not None:
            worker_id = runtime.worker_id
            return runtime.task, worker_id, attempt_id
        return None

    async def _finish_cancel_action(self, action: CancelAction) -> None:
        task, worker_id, attempt_id = action
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if worker_id is not None:
            await self.worker_pool.delete_job(worker_id, attempt_id)

    async def handle_file_changed(self, file_id: int, stat: FileStat) -> None:
        cancel_action: CancelAction | None = None
        job_id: int | None = None
        async with self.state.state_lock:
            async with self.db.session() as session:
                file = await session.get(
                    MediaFile, file_id, options=[selectinload(MediaFile.job)]
                )
                if file is None:
                    return
                output_path = Path(file.output_path)
                safe_unlink(pending_path_for(output_path))
                safe_unlink(output_path)
                file.size_bytes = stat.size
                file.mtime_ns = stat.mtime_ns
                now = now_epoch()
                job = file.job
                if job is None:
                    job = Job(
                        file_id=file.id,
                        state="queued",
                        processing_tries=0,
                        settle_until_epoch=now + self.settings.settle_seconds,
                        needs_probe=True,
                        created_at_epoch=now,
                        updated_at_epoch=now,
                    )
                    session.add(job)
                    await session.flush()
                else:
                    cancel_action = await self._cancel_attempt_locked(
                        session, job, "cancelled", "Source changed"
                    )
                    job.state = "queued"
                    job.processing_tries = 0
                    job.error_string = None
                    job.next_retry_at_epoch = None
                    job.settle_until_epoch = now + self.settings.settle_seconds
                    job.needs_probe = True
                    job.worker_id = None
                    job.updated_at_epoch = now
                job_id = job.id
                await session.commit()
        if job_id is not None:
            self.state.progress.pop(job_id, None)
        if cancel_action is not None:
            await self._finish_cancel_action(cancel_action)
        self.state.touch()

    async def handle_file_missing(self, file_id: int) -> None:
        cancel_action: CancelAction | None = None
        job_id: int | None = None
        async with self.state.state_lock:
            async with self.db.session() as session:
                file = await session.get(
                    MediaFile, file_id, options=[selectinload(MediaFile.job)]
                )
                if file is None:
                    return
                output_path = Path(file.output_path)
                safe_unlink(pending_path_for(output_path))
                job = file.job
                if job is not None:
                    job_id = job.id
                    cancel_action = await self._cancel_attempt_locked(
                        session, job, "cancelled", "Source no longer exists"
                    )
                await session.delete(file)
                await session.commit()
        if job_id is not None:
            self.state.progress.pop(job_id, None)
        if cancel_action is not None:
            await self._finish_cancel_action(cancel_action)
        self.state.touch()

    async def fail_attempt(self, info: AttemptInfo, error_string: str) -> None:
        failed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                attempt = await session.get(Attempt, info.attempt_id)
                job = await session.get(Job, info.job_id)
                if (
                    attempt is None
                    or job is None
                    or attempt.state not in ACTIVE_ATTEMPT_STATES
                    or job.current_attempt_id != info.attempt_id
                ):
                    return
                now = now_epoch()
                attempt.state = "failed"
                attempt.error_string = error_string
                attempt.ended_at_epoch = now
                job.state = "failed"
                job.error_string = error_string
                job.current_attempt_id = None
                job.needs_probe = False
                job.settle_until_epoch = 0.0
                job.worker_id = info.worker_id
                if job.processing_tries < self.settings.max_processing_tries:
                    job.next_retry_at_epoch = now + self.settings.scan_interval_seconds
                else:
                    job.next_retry_at_epoch = None
                job.updated_at_epoch = now
                safe_unlink(pending_path_for(info.output_path))
                await session.commit()
                failed = True
                self.state.progress.pop(info.job_id, None)
                self.state.touch()
        if not failed:
            return
        log.error(f"Optimization failed for {info.source_path}: {error_string}")
        self.notifications.notify(
            "Optimization failed",
            f"Failed to optimize {info.source_path}: {error_string}",
        )
        if not self.state.stopping:
            await self.worker_pool.delete_job(info.worker_id, info.attempt_id)

    async def requeue_attempt(
        self,
        attempt_id: str,
        reason: str,
        *,
        decrement_try: bool,
        avoid_worker_id: int | None = None,
    ) -> None:
        task: asyncio.Task[None] | None = None
        async with self.state.state_lock:
            async with self.db.session() as session:
                attempt = await session.get(Attempt, attempt_id)
                if attempt is None or attempt.state not in ACTIVE_ATTEMPT_STATES:
                    return
                job = await session.get(Job, attempt.job_id)
                now = now_epoch()
                attempt.state = "superseded"
                attempt.error_string = reason
                attempt.ended_at_epoch = now
                runtime = self.state.active_attempts.pop(attempt_id, None)
                if runtime is not None:
                    task = runtime.task
                if job is None or job.current_attempt_id != attempt_id:
                    await session.commit()
                else:
                    job.state = "queued"
                    job.current_attempt_id = None
                    job.error_string = None
                    job.next_retry_at_epoch = None
                    job.settle_until_epoch = 0.0
                    job.needs_probe = False
                    if decrement_try:
                        job.processing_tries = max(0, job.processing_tries - 1)
                    job.worker_id = None
                    job.updated_at_epoch = now
                    media = await session.get(MediaFile, job.file_id)
                    if media is not None:
                        safe_unlink(pending_path_for(Path(media.output_path)))
                    await session.commit()
                    self.state.progress.pop(job.id, None)
                    log.warning(f"Requeued job {job.id}: {reason}")
                    self.state.touch()
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if avoid_worker_id is not None:
            runtime = self.state.workers.get(avoid_worker_id)
            if runtime is not None:
                runtime.cooldown_until = time.monotonic() + 5.0

    async def retry_job(self, job_id: int) -> bool:
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = await session.get(Job, job_id)
                if job is None or job.state != "failed":
                    return False
                media = await session.get(MediaFile, job.file_id)
                if media is not None:
                    try:
                        stat = await asyncio.to_thread(stat_file, Path(media.source_path))
                    except OSError:
                        stat = None
                    if stat is not None:
                        # The source may have been fixed/replaced while the job
                        # was failed; pick up the current size/mtime before probing.
                        media.size_bytes = stat.size
                        media.mtime_ns = stat.mtime_ns
                job.state = "queued"
                job.processing_tries = 0
                job.error_string = None
                job.next_retry_at_epoch = None
                job.settle_until_epoch = 0.0
                job.needs_probe = True
                job.updated_at_epoch = now_epoch()
                await session.commit()
        self.state.touch()
        return True
