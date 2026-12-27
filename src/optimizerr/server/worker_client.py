from __future__ import annotations

import hashlib
import logging
from collections.abc import AsyncIterator, Callable

import httpx

from optimizerr.shared.models import WorkerJobSpec, WorkerJobStatus, WorkerStatusResponse, WorkerUploadResponse
from optimizerr.server.rate_limiter import TransferRateLimiter

log = logging.getLogger(f"optimizerr.{__name__}")

TRANSFER_CHUNK_SIZE = 64 * 1024 * 1024
TRANSFER_PIECE_SIZE = 256 * 1024
TRANSIENT_HTTP_STATUSES = frozenset({408, 429, 502, 503, 504})


def _json_detail(response: httpx.Response, default: str) -> str:
    try:
        payload = response.json()
    except Exception:
        return default
    if isinstance(payload, dict) and isinstance(payload.get("detail"), str):
        return payload["detail"]
    return default


def _transient_error(label: str, response: httpx.Response) -> None:
    if response.status_code in TRANSIENT_HTTP_STATUSES:
        raise WorkerConnectionError(
            f"Worker {label} returned transient HTTP {response.status_code}"
        )


class WorkerClientError(Exception):
    pass


class WorkerConnectionError(WorkerClientError):
    """Network-level failure talking to a worker."""


class WorkerAuthError(WorkerClientError):
    pass


class WorkerBusyError(WorkerClientError):
    pass


class WorkerInsufficientStorageError(WorkerClientError):
    pass


class WorkerOffsetMismatch(WorkerClientError):
    def __init__(self, received_bytes: int) -> None:
        super().__init__(f"Worker expected offset {received_bytes}")
        self.received_bytes = received_bytes


class WorkerStateConflict(WorkerClientError):
    """The worker already moved the job past receiving source data."""


class WorkerResultUnavailable(WorkerClientError):
    pass


class WorkerClient:
    def __init__(self, timeout_seconds: float = 3.0) -> None:
        self._http = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=timeout_seconds,
                read=max(timeout_seconds, 10.0),
                write=timeout_seconds,
                pool=timeout_seconds,
            ),
            follow_redirects=False,
        )

    async def close(self) -> None:
        await self._http.aclose()

    @staticmethod
    def _headers(api_key: str, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {api_key}"}
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _wrap_transport(exc: Exception) -> WorkerConnectionError:
        return WorkerConnectionError(f"Could not communicate with worker: {exc}")

    async def get_status(self, url: str, api_key: str, *, timeout: float = 3.0) -> WorkerStatusResponse:
        try:
            response = await self._http.get(
                f"{url.rstrip('/')}/v1/status",
                headers=self._headers(api_key),
                timeout=httpx.Timeout(connect=timeout, read=timeout, write=timeout, pool=timeout),
            )
        except httpx.HTTPError as exc:
            raise self._wrap_transport(exc) from exc
        if response.status_code == 401:
            raise WorkerAuthError("Worker rejected the API key")
        _transient_error("status", response)
        if response.status_code != 200:
            raise WorkerClientError(f"Worker status returned HTTP {response.status_code}")
        try:
            return WorkerStatusResponse.model_validate(response.json())
        except Exception as exc:
            raise WorkerClientError(f"Invalid worker status response: {exc}") from exc

    async def create_job(
        self, url: str, api_key: str, attempt_id: str, spec: WorkerJobSpec
    ) -> WorkerJobStatus:
        try:
            response = await self._http.put(
                f"{url.rstrip('/')}/v1/jobs/{attempt_id}",
                headers=self._headers(api_key),
                json=spec.model_dump(mode="json"),
            )
        except httpx.HTTPError as exc:
            raise self._wrap_transport(exc) from exc
        if response.status_code == 401:
            raise WorkerAuthError("Worker rejected the API key")
        _transient_error("create job", response)
        if response.status_code == 409:
            raise WorkerBusyError(_json_detail(response, "Worker is busy"))
        if response.status_code == 507:
            raise WorkerInsufficientStorageError(_json_detail(response, "Insufficient disk space"))
        if response.status_code != 200:
            raise WorkerClientError(f"Worker create job returned HTTP {response.status_code}: {response.text}")
        try:
            return WorkerJobStatus.model_validate(response.json())
        except Exception as exc:
            raise WorkerClientError(f"Invalid worker job response: {exc}") from exc

    async def upload_chunk(
        self,
        url: str,
        api_key: str,
        attempt_id: str,
        *,
        offset: int,
        data: bytes,
        sha256_hex: str,
        limiter: TransferRateLimiter,
        on_progress: Callable[[int], None] | None = None,
    ) -> WorkerUploadResponse:
        async def body() -> AsyncIterator[bytes]:
            sent = 0
            for index in range(0, len(data), TRANSFER_PIECE_SIZE):
                piece = data[index : index + TRANSFER_PIECE_SIZE]
                await limiter.acquire(len(piece))
                sent += len(piece)
                if on_progress is not None:
                    on_progress(offset + sent)
                yield piece
            if not data:
                await limiter.acquire(0)
                yield b""

        headers = self._headers(
            api_key,
            {
                "X-Chunk-SHA256": sha256_hex,
                "Content-Length": str(len(data)),
                "Content-Type": "application/octet-stream",
            },
        )
        try:
            response = await self._http.put(
                f"{url.rstrip('/')}/v1/jobs/{attempt_id}/source",
                params={"offset": offset},
                headers=headers,
                content=body(),
                timeout=httpx.Timeout(connect=3.0, read=15.0, write=60.0, pool=3.0),
            )
        except httpx.HTTPError as exc:
            raise self._wrap_transport(exc) from exc
        if response.status_code == 401:
            raise WorkerAuthError("Worker rejected the API key")
        _transient_error("upload", response)
        if response.status_code == 409:
            try:
                payload = response.json()
            except Exception:
                payload = {}
            if isinstance(payload, dict):
                if isinstance(payload.get("received_bytes"), int):
                    raise WorkerOffsetMismatch(payload["received_bytes"])
                if payload.get("code") == "state":
                    raise WorkerStateConflict(payload.get("detail", "Worker rejected upload"))
                raise WorkerClientError(payload.get("detail", "Worker rejected upload"))
            raise WorkerClientError("Worker rejected upload")
        if response.status_code == 404:
            raise WorkerResultUnavailable("Worker no longer has this job")
        if response.status_code == 507:
            raise WorkerInsufficientStorageError(_json_detail(response, "Insufficient disk space"))
        if response.status_code != 200:
            raise WorkerClientError(
                f"Worker upload returned HTTP {response.status_code}: {response.text[:500]}"
            )
        try:
            return WorkerUploadResponse.model_validate(response.json())
        except Exception as exc:
            raise WorkerClientError(f"Invalid worker upload response: {exc}") from exc

    async def download_chunk(
        self,
        url: str,
        api_key: str,
        attempt_id: str,
        *,
        offset: int,
        length: int,
        limiter: TransferRateLimiter,
        on_progress: Callable[[int], None] | None = None,
    ) -> tuple[bytes, str, int]:
        """Download one bounded range chunk, throttled while it is received."""
        end = offset + length - 1
        headers = self._headers(api_key, {"Range": f"bytes={offset}-{end}"})
        buffer = bytearray()
        try:
            async with self._http.stream(
                "GET",
                f"{url.rstrip('/')}/v1/jobs/{attempt_id}/result",
                headers=headers,
                timeout=httpx.Timeout(connect=3.0, read=30.0, write=10.0, pool=3.0),
            ) as response:
                if response.status_code == 401:
                    raise WorkerAuthError("Worker rejected the API key")
                if response.status_code == 404:
                    raise WorkerResultUnavailable("Worker result is not available")
                if response.status_code in TRANSIENT_HTTP_STATUSES:
                    raise WorkerConnectionError(
                        f"Worker result download returned transient HTTP {response.status_code}"
                    )
                if response.status_code not in (200, 206):
                    raise WorkerClientError(
                        f"Worker result download returned HTTP {response.status_code}"
                    )
                sha_header = response.headers.get("X-Chunk-SHA256", "")
                result_size = int(response.headers.get("X-Result-Size", "0"))
                async for piece in response.aiter_raw(chunk_size=TRANSFER_PIECE_SIZE):
                    if not piece:
                        continue
                    if len(buffer) + len(piece) > length:
                        raise WorkerClientError(
                            f"Worker returned more than the requested {length} bytes"
                        )
                    await limiter.acquire(len(piece))
                    buffer.extend(piece)
                    if on_progress is not None:
                        on_progress(offset + len(buffer))
        except (WorkerAuthError, WorkerResultUnavailable, WorkerClientError):
            raise
        except httpx.HTTPError as exc:
            raise self._wrap_transport(exc) from exc
        return bytes(buffer), sha_header, result_size

    async def delete_job(self, url: str, api_key: str, attempt_id: str) -> None:
        try:
            response = await self._http.delete(
                f"{url.rstrip('/')}/v1/jobs/{attempt_id}",
                headers=self._headers(api_key),
                timeout=httpx.Timeout(connect=2.0, read=3.0, write=2.0, pool=2.0),
            )
            if response.status_code not in (204, 404):
                log.warning(
                    f"Worker delete job {attempt_id} returned HTTP {response.status_code}"
                )
        except httpx.HTTPError as exc:
            log.warning(f"Could not tell worker {url} to delete job {attempt_id}: {exc}")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
