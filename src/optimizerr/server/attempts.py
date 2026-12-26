from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sqlalchemy import select

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import (
    ACTIVE_ATTEMPT_STATES,
    ACTIVE_JOB_STATES,
    Attempt,
    Job,
    MediaFile,
)
from optimizerr.server.filesystem import now_epoch, stat_file
from optimizerr.server.job_lifecycle import JobLifecycle
from optimizerr.server.publisher import ResultPublisher
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import (
    AttemptInfo,
    AttemptRequeue,
    AttemptRuntime,
    FileStat,
    RuntimeState,
    SourceChangedDuringJob,
    SourceMissingDuringJob,
    WorkerJobFailed,
)
from optimizerr.server.transfers import ResultTransfer, SourceTransfer
from optimizerr.server.worker_client import (
    WorkerAuthError,
    WorkerBusyError,
    WorkerClient,
    WorkerClientError,
    WorkerConnectionError,
    WorkerInsufficientStorageError,
)
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.models import (
    ProgressContract,
    WorkerJobSpec,
    WorkerStatusResponse,
)
from optimizerr.shared.progress import progress_contract

log = logging.getLogger(f"optimizerr.{__name__}")

TRANSCODE_POLL_SECONDS = 0.25


class AttemptRunner:
    """Drives individual attempt lifecycles: upload, transcode wait, download and publish."""

    def __init__(
        self,
        settings: ServerSettings,
        db: DatabaseManager,
        state: RuntimeState,
        worker_pool: WorkerPool,
        job_lifecycle: JobLifecycle,
        publisher: ResultPublisher,
        client: WorkerClient,
        limiter: TransferRateLimiter,
    ) -> None:
        self.settings = settings
        self.db = db
        self.state = state
        self.worker_pool = worker_pool
        self.job_lifecycle = job_lifecycle
        self.publisher = publisher
        self.client = client
        self.limiter = limiter
        self.source_transfer = SourceTransfer(client, limiter, worker_pool, state.upload_lock)
        self.result_transfer = ResultTransfer(client, limiter, worker_pool)

    def spawn(self, attempt_id: str) -> None:
        runtime = self.state.active_attempts.get(attempt_id)
        if runtime is None:
            return
        runtime.task = asyncio.create_task(
            self._drive_attempt(attempt_id), name=f"attempt-{attempt_id}"
        )

    async def recover_active_attempts(self) -> None:
        async with self.state.state_lock:
            async with self.db.session() as session:
                active_attempts = (
                    await session.execute(
                        select(Attempt, Job, MediaFile)
                        .join(Job, Attempt.job_id == Job.id)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(Attempt.state.in_(ACTIVE_ATTEMPT_STATES))
                    )
                ).all()
                for attempt, job, _media in active_attempts:
                    if job.current_attempt_id != attempt.id or job.state not in ACTIVE_JOB_STATES:
                        attempt.state = "superseded"
                        attempt.ended_at_epoch = now_epoch()
                        continue
                    if attempt.worker_id is None or attempt.worker_id not in self.state.workers:
                        job.state = "queued"
                        job.current_attempt_id = None
                        job.next_retry_at_epoch = None
                        job.processing_tries = max(0, job.processing_tries - 1)
                        job.worker_id = None
                        job.updated_at_epoch = now_epoch()
                        attempt.state = "superseded"
                        attempt.ended_at_epoch = now_epoch()
                        continue
                    runtime = AttemptRuntime(
                        attempt_id=attempt.id,
                        job_id=job.id,
                        worker_id=attempt.worker_id,
                    )
                    self.state.active_attempts[attempt.id] = runtime
                    self.state.progress[job.id] = None
                # Any job marked active without a live attempt goes back to the queue.
                orphan_jobs = (
                    await session.execute(
                        select(Job).where(
                            Job.state.in_(ACTIVE_JOB_STATES),
                            Job.current_attempt_id.is_(None),
                        )
                    )
                ).scalars().all()
                for job in orphan_jobs:
                    job.state = "queued"
                    job.processing_tries = max(0, job.processing_tries - 1)
                    job.next_retry_at_epoch = None
                    job.worker_id = None
                    job.updated_at_epoch = now_epoch()
                await session.commit()

        for attempt_id in list(self.state.active_attempts):
            self.spawn(attempt_id)
        if self.state.active_attempts:
            log.info(f"Recovered {len(self.state.active_attempts)} active job(s) after restart")

    async def _load_attempt_info(self, attempt_id: str) -> AttemptInfo | None:
        async with self.db.session() as session:
            row = (
                await session.execute(
                    select(Attempt, Job, MediaFile)
                    .join(Job, Attempt.job_id == Job.id)
                    .join(MediaFile, Job.file_id == MediaFile.id)
                    .where(Attempt.id == attempt_id)
                )
            ).first()
            if row is None:
                return None
            attempt, job, media = row
            if (
                attempt.state not in ACTIVE_ATTEMPT_STATES
                or job.current_attempt_id != attempt_id
                or job.state not in ACTIVE_JOB_STATES
                or attempt.worker_id is None
            ):
                return None
            return AttemptInfo(
                attempt_id=attempt_id,
                job_id=job.id,
                file_id=media.id,
                worker_id=attempt.worker_id,
                source_path=Path(media.source_path),
                output_path=Path(media.output_path),
                source_size_bytes=media.size_bytes,
                source_mtime_ns=media.mtime_ns,
                duration_seconds=media.duration_seconds,
                is_hdr=media.is_hdr,
                source_name=Path(media.source_path).name,
            )

    async def _set_stage(self, info: AttemptInfo, stage: str) -> bool:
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
                    return False
                if attempt.state != stage or job.state != stage:
                    attempt.state = stage
                    job.state = stage
                    job.updated_at_epoch = now_epoch()
                    await session.commit()
                    self.state.touch()
        return True

    def _set_progress(self, info: AttemptInfo, progress: ProgressContract | None) -> None:
        runtime = self.state.active_attempts.get(info.attempt_id)
        if runtime is None:
            return
        runtime.progress = progress
        self.state.progress[info.job_id] = progress

    async def _status_with_retry(self, info: AttemptInfo, *, timeout: float = 3.0) -> WorkerStatusResponse:
        while True:
            runtime = self.worker_pool.runtime_for(info.worker_id)
            try:
                return await self.client.get_status(runtime.url, runtime.api_key, timeout=timeout)
            except WorkerConnectionError:
                await asyncio.sleep(0.5)
            except WorkerAuthError as exc:
                raise WorkerJobFailed(str(exc)) from exc

    async def _check_source(self, info: AttemptInfo) -> None:
        try:
            stat = await asyncio.to_thread(stat_file, info.source_path)
        except OSError:
            return
        if stat is None:
            raise SourceMissingDuringJob
        if stat.size != info.source_size_bytes or stat.mtime_ns != info.source_mtime_ns:
            raise SourceChangedDuringJob

    def _job_spec(self, info: AttemptInfo) -> WorkerJobSpec:
        return WorkerJobSpec(
            source_size_bytes=info.source_size_bytes,
            source_mtime_ns=info.source_mtime_ns,
            duration_seconds=info.duration_seconds,
            is_hdr=info.is_hdr,
            source_name=info.source_name,
        )

    async def _drive_attempt(self, attempt_id: str) -> None:
        info: AttemptInfo | None = None
        try:
            info = await self._load_attempt_info(attempt_id)
            if info is None:
                return
            await self._run_attempt(info)
        except asyncio.CancelledError:
            raise
        except SourceChangedDuringJob:
            if info is not None and not self.state.stopping:
                await self._driver_source_changed(info)
        except SourceMissingDuringJob:
            if info is not None and not self.state.stopping:
                await self.job_lifecycle.handle_file_missing(info.file_id)
        except AttemptRequeue as exc:
            if info is not None and not self.state.stopping:
                await self.job_lifecycle.requeue_attempt(
                    info.attempt_id,
                    exc.reason,
                    decrement_try=True,
                    avoid_worker_id=exc.avoid_worker_id,
                )
        except WorkerJobFailed as exc:
            if info is not None and not self.state.stopping:
                await self.job_lifecycle.fail_attempt(info, str(exc))
        except WorkerClientError as exc:
            if info is not None and not self.state.stopping:
                await self.job_lifecycle.fail_attempt(info, str(exc))
        except Exception as exc:
            if not self.state.stopping:
                if info is not None:
                    log.exception(f"Unexpected error driving attempt {attempt_id}")
                    await self.job_lifecycle.fail_attempt(info, str(exc))
                else:
                    log.exception(f"Unexpected error preparing attempt {attempt_id}")
        finally:
            self.state.active_attempts.pop(attempt_id, None)
            if info is not None and not any(
                ar.job_id == info.job_id for ar in self.state.active_attempts.values()
            ):
                # A newer attempt may already own this job's progress entry.
                self.state.progress.pop(info.job_id, None)

    async def _run_attempt(self, info: AttemptInfo) -> None:
        result_size: int | None = None
        # 1. Make sure the worker has this attempt and finish uploading the source.
        while True:
            status = await self._status_with_retry(info)
            job_status = status.job
            if job_status is not None and job_status.attempt_id != info.attempt_id:
                await asyncio.sleep(0.25)
                continue
            if job_status is None:
                runtime = self.worker_pool.runtime_for(info.worker_id)
                try:
                    await self.client.create_job(
                        runtime.url, runtime.api_key, info.attempt_id, self._job_spec(info)
                    )
                except WorkerBusyError:
                    await asyncio.sleep(0.25)
                    continue
                except WorkerInsufficientStorageError as exc:
                    raise AttemptRequeue(str(exc), avoid_worker_id=info.worker_id) from exc
                except WorkerAuthError as exc:
                    raise WorkerJobFailed(str(exc)) from exc
                continue
            if job_status.state == "failed":
                raise WorkerJobFailed(job_status.error_string or "Worker reported job failure")
            if job_status.state == "transcoded":
                result_size = job_status.result_size_bytes or 0
                break
            if job_status.state == "transcoding":
                break
            # receiving
            if not await self._set_stage(info, "uploading"):
                return
            offset = job_status.received_bytes
            if offset > info.source_size_bytes:
                raise AttemptRequeue("Worker has more source bytes than expected")
            upload_lost = await self.source_transfer.upload_remaining(
                info,
                offset,
                on_progress=lambda progress, _info=info: self._set_progress(_info, progress),
                check_source=self._check_source,
            )
            if upload_lost:
                continue
            self._set_progress(
                info,
                progress_contract(
                    "bytes", float(info.source_size_bytes), float(info.source_size_bytes), 0.0
                ),
            )
            break

        # 2. Wait for transcoding to finish.
        if result_size is None:
            if not await self._set_stage(info, "transcoding"):
                return
            self._set_progress(
                info, progress_contract("seconds", 0.0, info.duration_seconds, None)
            )
            while True:
                status = await self._status_with_retry(info)
                job_status = status.job
                if job_status is None or job_status.attempt_id != info.attempt_id:
                    raise AttemptRequeue("Worker lost the job")
                if job_status.state == "failed":
                    raise WorkerJobFailed(job_status.error_string or "Worker reported failure")
                if job_status.state == "transcoding":
                    if job_status.progress is not None:
                        self._set_progress(info, job_status.progress)
                    await asyncio.sleep(TRANSCODE_POLL_SECONDS)
                    continue
                if job_status.state == "transcoded":
                    result_size = job_status.result_size_bytes or 0
                    break
                if job_status.state == "receiving":
                    raise AttemptRequeue("Worker reported unexpected upload state")
            self._set_progress(
                info,
                progress_contract("seconds", info.duration_seconds, info.duration_seconds, 0.0),
            )

        # 3. Download the result in bounded, checksummed chunks.
        if not await self._set_stage(info, "downloading"):
            return
        pending_path = await self.result_transfer.download(
            info,
            result_size,
            on_progress=lambda progress, _info=info: self._set_progress(_info, progress),
            check_source=self._check_source,
        )

        # 4. Validate the source once more and atomically publish the result.
        await self.publisher.publish(info, result_size, pending_path)

    async def _driver_source_changed(self, info: AttemptInfo) -> None:
        try:
            stat = await asyncio.to_thread(stat_file, info.source_path)
        except OSError:
            return
        if stat is None:
            await self.job_lifecycle.handle_file_missing(info.file_id)
        else:
            await self.job_lifecycle.handle_file_changed(info.file_id, stat)
