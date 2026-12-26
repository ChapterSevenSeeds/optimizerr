from __future__ import annotations

import asyncio
import logging
import time
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import Attempt, Job, MediaFile
from optimizerr.server.attempts import AttemptRunner
from optimizerr.server.filesystem import now_epoch
from optimizerr.server.notifications import NotificationService
from optimizerr.server.state import AttemptRuntime, RuntimeState, WorkerRuntime
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.media import format_size, probe_media_file

log = logging.getLogger(f"optimizerr.{__name__}")


class JobScheduler:
    """Probes settled sources and assigns queued jobs to available workers."""

    def __init__(
        self,
        settings: ServerSettings,
        db: DatabaseManager,
        state: RuntimeState,
        worker_pool: WorkerPool,
        attempt_runner: AttemptRunner,
        notifications: NotificationService,
    ) -> None:
        self.settings = settings
        self.db = db
        self.state = state
        self.worker_pool = worker_pool
        self.attempt_runner = attempt_runner
        self.notifications = notifications
        self._probing_jobs: set[int] = set()
        self._probe_tasks: set[asyncio.Task[None]] = set()

    async def loop(self) -> None:
        while not self.state.stopping:
            try:
                await self.prepare_probes()
                await self.dispatch_available()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Scheduler iteration failed")
            await asyncio.sleep(0.2)

    async def shutdown(self) -> None:
        for task in list(self._probe_tasks):
            task.cancel()
        for task in list(self._probe_tasks):
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def prepare_probes(self) -> None:
        current_epoch = now_epoch()
        async with self.db.session() as session:
            candidates = (
                await session.execute(
                    select(
                        Job.id,
                        MediaFile.id,
                        MediaFile.source_path,
                        MediaFile.size_bytes,
                        MediaFile.mtime_ns,
                    )
                    .join(MediaFile, Job.file_id == MediaFile.id)
                    .where(
                        Job.needs_probe.is_(True),
                        Job.settle_until_epoch <= current_epoch,
                        Job.id.notin_(self._probing_jobs),
                    )
                )
            ).all()
            rows = []
            for job_id, file_id, source_path, size_bytes, mtime_ns in candidates:
                job = await session.get(Job, job_id)
                if job is None:
                    continue
                if job.state == "queued":
                    rows.append((job_id, file_id, source_path, size_bytes, mtime_ns))
                elif (
                    job.state == "failed"
                    and job.next_retry_at_epoch is not None
                    and job.next_retry_at_epoch <= current_epoch
                    and job.processing_tries < self.settings.max_processing_tries
                ):
                    rows.append((job_id, file_id, source_path, size_bytes, mtime_ns))

        for job_id, file_id, source_path, size_bytes, mtime_ns in rows:
            self._probing_jobs.add(job_id)
            task = asyncio.create_task(
                self._probe_job(job_id, file_id, source_path, size_bytes, mtime_ns),
                name=f"probe-{job_id}",
            )
            self._probe_tasks.add(task)
            task.add_done_callback(self._probe_tasks.discard)

    async def _probe_job(
        self,
        job_id: int,
        file_id: int,
        source_path: str,
        size_bytes: int,
        mtime_ns: int,
    ) -> None:
        failed_notification: str | None = None
        try:
            try:
                probe = await asyncio.to_thread(probe_media_file, Path(source_path))
                probe_exc: Exception | None = None
            except Exception as exc:
                probe = None
                probe_exc = exc
            async with self.state.state_lock:
                async with self.db.session() as session:
                    job = await session.get(Job, job_id)
                    file = await session.get(MediaFile, file_id)
                    if job is None or file is None or not job.needs_probe:
                        return
                    if file.size_bytes != size_bytes or file.mtime_ns != mtime_ns:
                        # File changed while probing; let the watcher/next scan reschedule.
                        return
                    now = now_epoch()
                    if probe is None:
                        job.processing_tries += 1
                        job.state = "failed"
                        job.error_string = f"Failed to probe media: {probe_exc}"
                        job.needs_probe = True
                        if job.processing_tries < self.settings.max_processing_tries:
                            job.next_retry_at_epoch = now + self.settings.scan_interval_seconds
                        else:
                            job.next_retry_at_epoch = None
                        job.updated_at_epoch = now
                        log.warning(f"Failed to probe {source_path}: {probe_exc}")
                        if job.processing_tries >= self.settings.max_processing_tries:
                            failed_notification = (
                                f"Failed to optimize {source_path}: {job.error_string}"
                            )
                        elif job.processing_tries == 1:
                            self.notifications.notify(
                                "Optimization failed",
                                f"Failed to optimize {source_path}: {job.error_string}",
                            )
                    elif not probe.is_4k_or_higher:
                        log.info(f"Skipping non-4K file: {source_path}")
                        file.is_4k = False
                        file.duration_seconds = probe.duration_seconds
                        file.is_hdr = probe.is_hdr
                        await session.delete(job)
                    else:
                        file.is_4k = True
                        file.duration_seconds = probe.duration_seconds
                        file.is_hdr = probe.is_hdr
                        job.needs_probe = False
                        if job.state == "failed":
                            job.processing_tries = 0
                            job.error_string = None
                            job.state = "queued"
                            job.next_retry_at_epoch = None
                        job.updated_at_epoch = now
                    await session.commit()
            self.state.touch()
            if failed_notification is not None:
                self.notifications.notify("Optimization failed", failed_notification)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception(f"Unexpected error probing job {job_id}")
        finally:
            self._probing_jobs.discard(job_id)

    def available_workers(self) -> list[WorkerRuntime]:
        busy_workers = {ar.worker_id for ar in self.state.active_attempts.values()}
        now = time.monotonic()
        available: list[WorkerRuntime] = []
        for runtime in self.state.workers.values():
            if not runtime.enabled or not runtime.online or not runtime.protocol_ok:
                continue
            if runtime.id in busy_workers or runtime.cooldown_until > now:
                continue
            if runtime.status is None:
                continue
            if (
                runtime.status.job is not None
                and runtime.status.job.attempt_id in self.state.active_attempts
            ):
                continue
            available.append(runtime)
        return available

    async def dispatch_available(self) -> None:
        while not self.state.stopping:
            available = self.available_workers()
            if not available:
                return
            dispatched = False
            async with self.state.state_lock:
                current_epoch = now_epoch()
                async with self.db.session() as session:
                    candidates = (
                        await session.execute(
                            select(Job)
                            .options(selectinload(Job.media_file))
                            .where(
                                Job.needs_probe.is_(False),
                                Job.current_attempt_id.is_(None),
                                Job.settle_until_epoch <= current_epoch,
                                Job.processing_tries < self.settings.max_processing_tries,
                                (Job.state == "queued")
                                | (
                                    (Job.state == "failed")
                                    & Job.next_retry_at_epoch.is_not(None)
                                    & (Job.next_retry_at_epoch <= current_epoch)
                                ),
                            )
                            .order_by(Job.id)
                        )
                    ).scalars().all()
                    if not candidates:
                        return
                    # Available workers exclude anyone with an active attempt.
                    worker = available[0]
                    job = candidates[0]
                    media = job.media_file
                    attempt_id = uuid.uuid4().hex
                    now = now_epoch()
                    attempt = Attempt(
                        id=attempt_id,
                        job_id=job.id,
                        worker_id=worker.id,
                        state="uploading",
                        started_at_epoch=now,
                    )
                    job.state = "uploading"
                    job.processing_tries += 1
                    job.error_string = None
                    job.next_retry_at_epoch = None
                    job.current_attempt_id = attempt_id
                    job.worker_id = worker.id
                    job.updated_at_epoch = now
                    session.add(attempt)
                    await session.commit()
                    runtime = AttemptRuntime(
                        attempt_id=attempt_id,
                        job_id=job.id,
                        worker_id=worker.id,
                    )
                    self.state.active_attempts[attempt_id] = runtime
                    self.state.progress[job.id] = None
                    self.attempt_runner.spawn(attempt_id)
                    dispatched = True
                    log.info(
                        f"Dispatching {media.source_path} ({format_size(media.size_bytes)}) "
                        f"to worker {worker.name} as attempt {attempt_id}"
                    )
                    self.notifications.notify(
                        "Optimization started",
                        f"Started optimizing {media.source_path} "
                        f"({format_size(media.size_bytes)}) to {media.output_path} "
                        f"using worker {worker.name}.",
                    )
            if dispatched:
                self.state.touch()
