from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path

from optimizerr.server.filesystem import (
    read_source_chunk,
    safe_unlink,
    write_pending_chunk,
)
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import (
    AttemptInfo,
    AttemptRequeue,
    SourceChangedDuringJob,
    SourceMissingDuringJob,
    WorkerJobFailed,
)
from optimizerr.server.worker_client import (
    TRANSFER_CHUNK_SIZE,
    WorkerAuthError,
    WorkerBusyError,
    WorkerClient,
    WorkerConnectionError,
    WorkerInsufficientStorageError,
    WorkerOffsetMismatch,
    WorkerResultUnavailable,
    sha256_hex,
)
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.media import pending_path_for
from optimizerr.shared.models import ProgressContract
from optimizerr.shared.progress import progress_contract

ProgressSink = Callable[[ProgressContract], None]
SourceCheck = Callable[[AttemptInfo], Awaitable[None]]


class SourceTransfer:
    """Uploads source chunks to a worker while respecting the global rate limit."""

    def __init__(
        self,
        client: WorkerClient,
        limiter: TransferRateLimiter,
        worker_pool: WorkerPool,
        upload_lock: asyncio.Lock,
    ) -> None:
        self.client = client
        self.limiter = limiter
        self.worker_pool = worker_pool
        self.upload_lock = upload_lock

    async def upload_remaining(
        self,
        info: AttemptInfo,
        offset: int,
        *,
        on_progress: ProgressSink,
        check_source: SourceCheck,
    ) -> bool:
        """Upload from offset. Returns True when the worker lost the job."""
        upload_lost = False
        upload_lock_held = False
        try:
            while offset < info.source_size_bytes:
                await check_source(info)
                chunk_len = min(TRANSFER_CHUNK_SIZE, info.source_size_bytes - offset)
                try:
                    data = await asyncio.to_thread(
                        read_source_chunk, info.source_path, offset, chunk_len
                    )
                except FileNotFoundError as exc:
                    raise SourceMissingDuringJob from exc
                if len(data) != chunk_len:
                    raise SourceChangedDuringJob
                digest = sha256_hex(data)
                runtime = self.worker_pool.runtime_for(info.worker_id)
                total = float(info.source_size_bytes)

                def upload_progress(processed: int, _total: float = total) -> None:
                    on_progress(
                        progress_contract("bytes", float(processed), _total, None)
                    )

                if not upload_lock_held:
                    await self.upload_lock.acquire()
                    upload_lock_held = True
                try:
                    response = await self.client.upload_chunk(
                        runtime.url,
                        runtime.api_key,
                        info.attempt_id,
                        offset=offset,
                        data=data,
                        sha256_hex=digest,
                        limiter=self.limiter,
                        on_progress=upload_progress,
                    )
                    offset = response.received_bytes
                    if response.state in ("transcoding", "transcoded"):
                        break
                except WorkerOffsetMismatch as exc:
                    offset = exc.received_bytes
                except WorkerResultUnavailable:
                    upload_lost = True
                    break
                except WorkerConnectionError:
                    # Let other jobs use the upload slot while this worker is unreachable.
                    self.upload_lock.release()
                    upload_lock_held = False
                    await asyncio.sleep(0.5)
                except WorkerBusyError as exc:
                    raise AttemptRequeue(str(exc), avoid_worker_id=info.worker_id) from exc
                except WorkerInsufficientStorageError as exc:
                    raise AttemptRequeue(str(exc), avoid_worker_id=info.worker_id) from exc
                except WorkerAuthError as exc:
                    raise WorkerJobFailed(str(exc)) from exc
        finally:
            if upload_lock_held:
                self.upload_lock.release()
        return upload_lost


class ResultTransfer:
    """Downloads a finished result in bounded, checksummed, resumable chunks."""

    def __init__(
        self,
        client: WorkerClient,
        limiter: TransferRateLimiter,
        worker_pool: WorkerPool,
    ) -> None:
        self.client = client
        self.limiter = limiter
        self.worker_pool = worker_pool

    async def download(
        self,
        info: AttemptInfo,
        result_size: int,
        *,
        on_progress: ProgressSink,
        check_source: SourceCheck,
    ) -> Path:
        pending_path = pending_path_for(info.output_path, info.attempt_id)
        pending_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            offset = pending_path.stat().st_size if pending_path.exists() else 0
        except OSError:
            offset = 0
        if offset > result_size or offset < 0:
            safe_unlink(pending_path)
            offset = 0
        total_result = float(result_size)
        on_progress(progress_contract("bytes", float(offset), total_result, None))

        checksum_failures = 0
        while offset < result_size:
            await check_source(info)
            chunk_len = min(TRANSFER_CHUNK_SIZE, result_size - offset)
            runtime = self.worker_pool.runtime_for(info.worker_id)

            def download_progress(processed: int, _total: float = total_result) -> None:
                on_progress(
                    progress_contract("bytes", float(processed), _total, None)
                )

            try:
                data, sha_header, reported_size = await self.client.download_chunk(
                    runtime.url,
                    runtime.api_key,
                    info.attempt_id,
                    offset=offset,
                    length=chunk_len,
                    limiter=self.limiter,
                    on_progress=download_progress,
                )
            except WorkerResultUnavailable as exc:
                raise AttemptRequeue("Worker result disappeared") from exc
            except WorkerConnectionError:
                await asyncio.sleep(0.5)
                continue
            except WorkerAuthError as exc:
                raise WorkerJobFailed(str(exc)) from exc
            if reported_size != result_size:
                raise AttemptRequeue("Worker reported a different result size")
            if len(data) != chunk_len:
                raise AttemptRequeue("Worker returned a short result chunk")
            if not sha_header or sha_header.lower() != sha256_hex(data).lower():
                checksum_failures += 1
                if checksum_failures >= 3:
                    raise WorkerJobFailed("Result download failed checksum verification")
                continue
            await asyncio.to_thread(write_pending_chunk, pending_path, offset, data)
            offset += len(data)
            on_progress(progress_contract("bytes", float(offset), total_result, None))

        on_progress(progress_contract("bytes", total_result, total_result, 0.0))
        return pending_path
