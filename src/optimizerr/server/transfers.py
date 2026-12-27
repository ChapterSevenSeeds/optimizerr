from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from pathlib import Path

from optimizerr.server.filesystem import (
    PendingFileUnavailableError,
    await_blocking,
    read_source_chunk,
    safe_unlink,
    write_pending_chunk,
)
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import (
    AttemptInfo,
    AttemptRequeue,
    SourceChangedDuringJob,
    SourceCheckUnavailable,
    SourceMissingDuringJob,
    WorkerJobFailed,
)
from optimizerr.server.worker_client import (
    TRANSFER_CHUNK_SIZE,
    WorkerAuthError,
    WorkerClient,
    WorkerConnectionError,
    WorkerInsufficientStorageError,
    WorkerOffsetMismatch,
    WorkerResultUnavailable,
)
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.media import pending_path_for
from optimizerr.shared.models import ProgressContract
from optimizerr.shared.progress import progress_contract

ProgressSink = Callable[[ProgressContract], None]
SourceCheck = Callable[[AttemptInfo], Awaitable[None]]
OutputStorageCheck = Callable[[Path], Awaitable[bool]]


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read_source_chunk_hashed(
    path: Path, offset: int, length: int
) -> tuple[bytes, str]:
    data = read_source_chunk(path, offset, length)
    return data, hashlib.sha256(data).hexdigest()


def compute_download_resume(pending_path: Path, result_size: int) -> int:
    """Return the only offset that is safe to resume from after a restart.

    Each chunk is fsynced before the next one starts, so the largest chunk
    boundary strictly below the file size is durable. Anything after that
    (including a full-looking final partial chunk) may be lost or zero-filled
    and is downloaded again.
    """
    try:
        size = pending_path.stat().st_size
    except OSError:
        return 0
    if size <= 0:
        return 0
    if size > result_size:
        safe_unlink(pending_path)
        return 0
    return ((size - 1) // TRANSFER_CHUNK_SIZE) * TRANSFER_CHUNK_SIZE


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
                # Hold the shared upload slot before reading a chunk so waiting
                # attempts do not keep 64 MiB buffers alive.
                if not upload_lock_held:
                    await self.upload_lock.acquire()
                    upload_lock_held = True
                await check_source(info)
                chunk_len = min(TRANSFER_CHUNK_SIZE, info.source_size_bytes - offset)
                try:
                    data, digest = await asyncio.to_thread(
                        _read_source_chunk_hashed, info.source_path, offset, chunk_len
                    )
                except FileNotFoundError as exc:
                    raise SourceMissingDuringJob from exc
                if len(data) != chunk_len:
                    raise SourceChangedDuringJob
                runtime = self.worker_pool.runtime_for(info.worker_id)
                total = float(info.source_size_bytes)

                def upload_progress(processed: int, _total: float = total) -> None:
                    on_progress(
                        progress_contract("bytes", float(processed), _total, None)
                    )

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
                    data = b""
                    digest = ""
                    self.upload_lock.release()
                    upload_lock_held = False
                    await asyncio.sleep(0.5)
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
        check_output_storage: OutputStorageCheck,
    ) -> None:
        self.client = client
        self.limiter = limiter
        self.worker_pool = worker_pool
        self.check_output_storage = check_output_storage

    async def download(
        self,
        info: AttemptInfo,
        result_size: int,
        *,
        on_progress: ProgressSink,
        check_source: SourceCheck,
    ) -> Path:
        pending_path = pending_path_for(info.output_path, info.attempt_id)
        offset = await asyncio.to_thread(
            compute_download_resume, pending_path, result_size
        )
        total_result = float(result_size)
        on_progress(progress_contract("bytes", float(offset), total_result, None))

        checksum_failures = 0
        needs_resume = False
        while offset < result_size:
            if not await self.check_output_storage(info.output_path):
                needs_resume = True
                await asyncio.sleep(1.0)
                continue
            if needs_resume:
                offset = await asyncio.to_thread(
                    compute_download_resume, pending_path, result_size
                )
                on_progress(progress_contract("bytes", float(offset), total_result, None))
                needs_resume = False
            try:
                await check_source(info)
            except SourceCheckUnavailable:
                await asyncio.sleep(1.0)
                continue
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
            actual_sha = await asyncio.to_thread(_sha256_hex, data)
            if not sha_header or sha_header.lower() != actual_sha.lower():
                checksum_failures += 1
                if checksum_failures >= 3:
                    raise WorkerJobFailed("Result download failed checksum verification")
                continue
            # Re-check storage immediately before writing: a missing share must
            # not be recreated on the underlying local disk.
            if not await self.check_output_storage(info.output_path):
                needs_resume = True
                await asyncio.sleep(1.0)
                continue
            try:
                await await_blocking(write_pending_chunk, pending_path, offset, data)
            except PendingFileUnavailableError:
                offset = await asyncio.to_thread(
                    compute_download_resume, pending_path, result_size
                )
                on_progress(progress_contract("bytes", float(offset), total_result, None))
                continue
            offset += len(data)
            on_progress(progress_contract("bytes", float(offset), total_result, None))

        on_progress(progress_contract("bytes", total_result, total_result, 0.0))
        return pending_path
