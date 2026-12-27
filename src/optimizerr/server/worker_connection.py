from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx

from optimizerr import PROTOCOL_VERSION
from optimizerr.db import Worker
from optimizerr.protocol import WorkerJob, WorkerStatus
from optimizerr.server.rate_limiter import TransferRateLimiter

log = logging.getLogger(f"optimizerr.{__name__}")

TRANSFER_PIECE_BYTES = 256 * 1024
OFFLINE_AFTER_MISSED_POLLS = 5
OUTAGE_LIMIT_SECONDS = 300
OUTAGE_RETRY_SECONDS = 5

Report = Callable[[float], None]


class WorkerUnavailable(Exception):
    """The worker went away. The file it was processing is not to blame."""


class WorkerConnection:
    """The server's side of the worker HTTP API.

    Every request survives short outages: it waits for the worker to come back and
    then continues, transfers included.
    """

    def __init__(self, worker: Worker, limiter: TransferRateLimiter) -> None:
        self.id = worker.id
        self.name = worker.name
        self.status: WorkerStatus | None = None
        self.error: str | None = None
        self._missed_polls = 0
        self._limiter = limiter
        self._http = httpx.AsyncClient(
            base_url=worker.url,
            headers={"Authorization": f"Bearer {worker.api_key}"},
            timeout=30,
        )

    async def close(self) -> None:
        await self._http.aclose()

    @property
    def online(self) -> bool:
        return self.status is not None and self._missed_polls < OFFLINE_AFTER_MISSED_POLLS

    async def refresh(self) -> bool:
        """Update `status` or `error`, and return whether the worker can be used."""
        try:
            response = await self._http.get("/v1/status", timeout=5)
            if response.status_code == 401:
                raise ValueError("Worker rejected the API key")
            response.raise_for_status()
            status = WorkerStatus.model_validate_json(response.content)
            if status.protocol_version != PROTOCOL_VERSION:
                raise ValueError("Worker and server versions are not compatible")
        except (httpx.HTTPError, ValueError) as exc:
            self.error = str(exc) or type(exc).__name__
            self._missed_polls += 1
            return False
        self.status = status
        self.error = None
        self._missed_polls = 0
        return True

    async def start_job(self) -> WorkerJob:
        return await self._job_request("POST", "/v1/job")

    async def get_job(self) -> WorkerJob:
        return await self._job_request("GET", "/v1/job")

    async def start_transcode(self) -> WorkerJob:
        return await self._job_request("POST", "/v1/job/transcode")

    async def discard_job(self) -> None:
        try:
            await self._http.delete("/v1/job", timeout=5)
        except httpx.HTTPError:
            pass  # The next job replaces it.

    async def upload(self, source: Path, report: Report) -> None:
        size = source.stat().st_size
        with source.open("rb") as file:

            async def pieces() -> AsyncIterator[bytes]:
                while piece := await asyncio.to_thread(file.read, TRANSFER_PIECE_BYTES):
                    await self._limiter.acquire(len(piece))
                    yield piece
                    report(file.tell() / size)

            async def send_rest() -> None:
                offset = (await self.get_job()).received_bytes
                file.seek(offset)
                response = await self._http.put(
                    "/v1/job/source", params={"offset": offset}, content=pieces()
                )
                await _parse_job(response)

            await self._through_outages(send_rest)

    async def download(self, destination: Path, report: Report) -> None:
        size = (await self.get_job()).result_bytes
        with destination.open("wb") as file:

            async def receive_rest() -> None:
                headers = {"Range": f"bytes={file.tell()}-"}
                async with self._http.stream("GET", "/v1/job/result", headers=headers) as response:
                    await _raise_for_error(response)
                    async for piece in response.aiter_bytes(TRANSFER_PIECE_BYTES):
                        await self._limiter.acquire(len(piece))
                        await asyncio.to_thread(file.write, piece)
                        report(file.tell() / size)

            await self._through_outages(receive_rest)

    async def _job_request(self, method: str, path: str) -> WorkerJob:
        async def send() -> WorkerJob:
            return await _parse_job(await self._http.request(method, path))

        return await self._through_outages(send)

    async def _through_outages[T](self, action: Callable[[], Awaitable[T]]) -> T:
        while True:
            try:
                return await action()
            except httpx.TransportError as exc:
                log.warning(f"Lost connection to worker {self.name}: {exc!r}")
                await self._wait_until_back()

    async def _wait_until_back(self) -> None:
        deadline = time.monotonic() + OUTAGE_LIMIT_SECONDS
        while time.monotonic() < deadline:
            await asyncio.sleep(OUTAGE_RETRY_SECONDS)
            if await self.refresh():
                return
        raise WorkerUnavailable(f"Worker {self.name} did not come back: {self.error}")


async def _raise_for_error(response: httpx.Response) -> None:
    if response.status_code == 404:
        raise WorkerUnavailable("Worker restarted and lost the file")
    if response.status_code == 401:
        raise WorkerUnavailable("Worker rejected the API key")
    if response.is_error:
        await response.aread()
        raise RuntimeError(f"Worker returned HTTP {response.status_code}: {response.text}")


async def _parse_job(response: httpx.Response) -> WorkerJob:
    await _raise_for_error(response)
    job = WorkerJob.model_validate_json(response.content)
    if job.state == "failed":
        raise RuntimeError(job.error)
    return job
