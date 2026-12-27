from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING

from optimizerr.server.filesystem import safe_unlink
from optimizerr.server.transfers import ResultTransfer, SourceTransfer
from optimizerr.shared.media import pending_path_for
from optimizerr.server.state import (
    AttemptInfo,
    AttemptRequeue,
    SourceChangedDuringJob,
    SourceMissingDuringJob,
    WorkerJobFailed,
)
from optimizerr.server.worker_client import (
    WorkerAuthError,
    WorkerBusyError,
    WorkerClient,
    WorkerClientError,
    WorkerConnectionError,
    WorkerInsufficientStorageError,
    WorkerStateConflict,
)
from optimizerr.shared.models import WorkerJobSpec, WorkerStatusResponse
from optimizerr.shared.progress import progress_contract

if TYPE_CHECKING:
    from optimizerr.server.job_manager import JobManager

TRANSCODE_POLL_SECONDS = 0.25


class JobRunner:
    """Executes one attempt: upload, wait for transcode, download.

    Holds no database session and never changes job state directly. Every
    outcome is reported to JobManager, which owns all job writes.
    """

    def __init__(self, manager: JobManager) -> None:
        self.manager = manager
        self.source_transfer = SourceTransfer(
            manager.client, manager.limiter, manager.worker_pool, manager.state.upload_lock
        )
        self.result_transfer = ResultTransfer(
            manager.client, manager.limiter, manager.worker_pool
        )

    @property
    def client(self) -> WorkerClient:
        return self.manager.client

    async def run(self, info: AttemptInfo) -> None:
        try:
            await self._run(info)
        except SourceChangedDuringJob:
            # check_file already bumped the revision; the manager's reconcile
            # pass cancels this job and schedules a new one for the new revision.
            pass
        except SourceMissingDuringJob:
            status = await self.manager.record_file_deleted(info.file_id)
            if status == "unavailable":
                # The library vanished: requeue instead of leaving the job active.
                await self.manager.release(
                    info.attempt_id, "Source deletion could not be confirmed"
                )
        except AttemptRequeue as exc:
            await self.manager.release(
                info.attempt_id, exc.reason, avoid_worker_id=exc.avoid_worker_id
            )
        # WorkerJobFailed, WorkerClientError and CancelledError propagate to
        # the manager's wrapper, which records the outcome / cleans up.

    async def _status_with_retry(
        self, info: AttemptInfo, *, timeout: float = 3.0
    ) -> WorkerStatusResponse:
        while True:
            runtime = self.manager.worker_pool.runtime_for(info.worker_id)
            try:
                return await self.client.get_status(
                    runtime.url, runtime.api_key, timeout=timeout
                )
            except WorkerConnectionError:
                await asyncio.sleep(0.5)
            except WorkerAuthError as exc:
                raise WorkerJobFailed(str(exc)) from exc

    async def _check_source(self, info: AttemptInfo) -> None:
        # Raises AttemptRequeue when the worker has disappeared.
        self.manager.worker_pool.runtime_for(info.worker_id)
        status = await self.manager.check_file(info.file_id)
        if status == "missing":
            raise SourceMissingDuringJob
        if status == "changed":
            raise SourceChangedDuringJob
        if status == "error":
            raise AttemptRequeue("Could not re-check source")

    def _job_spec(self, info: AttemptInfo) -> WorkerJobSpec:
        return WorkerJobSpec(
            source_size_bytes=info.source_size_bytes,
            source_mtime_ns=info.source_mtime_ns,
            duration_seconds=info.duration_seconds,
            is_hdr=info.is_hdr,
            source_name=info.source_name,
        )

    async def _run(self, info: AttemptInfo) -> None:
        result_size: int | None = None
        # 1. Make sure the worker has this attempt and finish uploading the source.
        while True:
            status = await self._status_with_retry(info)
            job_status = status.job
            if job_status is not None and job_status.attempt_id != info.attempt_id:
                await asyncio.sleep(0.25)
                continue
            if job_status is None:
                runtime = self.manager.worker_pool.runtime_for(info.worker_id)
                # A lost worker job is encoded again; discard any partial result.
                await asyncio.to_thread(
                    safe_unlink, pending_path_for(info.output_path, info.attempt_id)
                )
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
                except WorkerConnectionError:
                    # The worker may have accepted the job before the reply was
                    # lost; re-poll status and retry with the same attempt id.
                    await asyncio.sleep(0.5)
                    continue
                continue
            if job_status.state == "failed":
                raise WorkerJobFailed(job_status.error_string or "Worker reported job failure")
            if job_status.state == "transcoded":
                result_size = job_status.result_size_bytes or 0
                break
            if job_status.state == "transcoding":
                break
            # receiving
            if not await self.manager.set_stage(info, "uploading"):
                return
            offset = job_status.received_bytes
            if offset > info.source_size_bytes:
                raise AttemptRequeue("Worker has more source bytes than expected")
            try:
                upload_lost = await self.source_transfer.upload_remaining(
                    info,
                    offset,
                    on_progress=lambda progress, _info=info: self.manager.set_progress(
                        _info, progress
                    ),
                    check_source=self._check_source,
                )
            except WorkerStateConflict:
                # Our last chunk reached the worker but its reply was lost; the
                # worker already moved on. Re-read status and continue.
                continue
            if upload_lost:
                continue
            self.manager.set_progress(
                info,
                progress_contract(
                    "bytes", float(info.source_size_bytes), float(info.source_size_bytes), 0.0
                ),
            )
            break

        # 2. Wait for transcoding to finish.
        if result_size is None:
            if not await self.manager.set_stage(info, "transcoding"):
                return
            self.manager.set_progress(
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
                        self.manager.set_progress(info, job_status.progress)
                    await asyncio.sleep(TRANSCODE_POLL_SECONDS)
                    continue
                if job_status.state == "transcoded":
                    result_size = job_status.result_size_bytes or 0
                    break
                if job_status.state == "receiving":
                    raise AttemptRequeue("Worker reported unexpected upload state")
            self.manager.set_progress(
                info,
                progress_contract(
                    "seconds", info.duration_seconds, info.duration_seconds, 0.0
                ),
            )

        # 3. Download the result in bounded, checksummed chunks.
        if not await self.manager.set_stage(info, "downloading"):
            return
        pending_path: Path = await self.result_transfer.download(
            info,
            result_size,
            on_progress=lambda progress, _info=info: self.manager.set_progress(
                _info, progress
            ),
            check_source=self._check_source,
        )

        # 4. Validate the source once more and atomically publish the result.
        await self.manager.complete(info, result_size, pending_path)
