from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, WebSocketException

from optimizerr import PROTOCOL_VERSION
from optimizerr.db import Worker
from optimizerr.protocol import FileVersion, WorkerJob, WorkerState, WorkerStateMessage
from optimizerr.server.live import LiveUpdates
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter

log = logging.getLogger(f"optimizerr.{__name__}")

TRANSFER_PIECE_BYTES = 256 * 1024
RECONNECT_SECONDS = 5
OFFLINE_AFTER_FAILURES = 3
OUTAGE_LIMIT_SECONDS = 300

Report = Callable[[float], None]


class WorkerUnavailable(Exception):
    """The worker went away. The file it was processing is not to blame."""


class WorkerConnection:
    """The server's side of the worker API.

    `run` follows the worker's state over a WebSocket. Everything else is an HTTP
    request, which survives short outages: it waits for the worker to come back and
    then continues, transfers included.
    """

    def __init__(
        self,
        worker: Worker,
        limiter: TransferRateLimiter,
        live: LiveUpdates,
        notifications: NotificationService,
    ) -> None:
        self.id = worker.id
        self.name = worker.name
        self.paused = worker.paused
        self.online = False
        self.state: WorkerState | None = None
        self.error: str | None = None
        # Set on every change. Clear it before looking, then wait for it.
        self.changed = asyncio.Event()
        self._limiter = limiter
        self._live = live
        self._notifications = notifications
        self._announced_online = False
        self._headers = {"Authorization": f"Bearer {worker.api_key}"}
        self._live_url = worker.url.rstrip("/").replace("http", "ws", 1) + "/v1/live"
        self._http = httpx.AsyncClient(base_url=worker.url, headers=self._headers, timeout=30)

    async def close(self) -> None:
        await self._http.aclose()

    async def run(self) -> None:
        """Follow the worker's state, and reconnect whenever the connection is lost."""
        failures = 0
        while True:
            try:
                # The delay is for localhost on Windows, where trying IPv6 first takes 2 seconds.
                async with connect(
                    self._live_url, additional_headers=self._headers, happy_eyeballs_delay=0.25
                ) as websocket:
                    async for frame in websocket:
                        self._receive(frame)
                        failures = 0
                error = "The worker closed the connection"
            except ConnectionClosed as exc:
                rejected = exc.rcvd is not None and exc.rcvd.code == 4401
                error = "Worker rejected the API key" if rejected else "Lost the connection"
            except ValueError:
                error = "Worker and server versions are not compatible"
            except (OSError, WebSocketException) as exc:
                error = str(exc) or type(exc).__name__
            self.online = False
            self.set_error(error)
            failures += 1
            if self._announced_online and failures == OFFLINE_AFTER_FAILURES:
                self._announce(online=False)
            await asyncio.sleep(RECONNECT_SECONDS)

    def _receive(self, frame: str | bytes) -> None:
        state = WorkerStateMessage.model_validate_json(frame).payload
        if state.protocol_version != PROTOCOL_VERSION:
            raise ValueError("Incompatible worker")
        self.state = state
        self.online = True
        self.set_error(None)
        if not self._announced_online:
            self._announce(online=True)

    def set_error(self, error: str | None) -> None:
        self.error = error
        self.changed.set()
        self._live.changed("workers")

    def _announce(self, online: bool) -> None:
        self._announced_online = online
        state = "online" if online else "offline"
        log.info(f"Worker {self.name} is {state}")
        self._notifications.notify(f"Worker {state}", f"Worker {self.name} is {state}.")

    async def start_job(self, file: FileVersion) -> WorkerJob:
        return await self._job_request("POST", "/v1/job", file)

    async def get_job(self) -> WorkerJob:
        return await self._job_request("GET", "/v1/job")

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
                if offset == size:
                    return
                file.seek(offset)
                response = await self._http.put(
                    "/v1/job/source", params={"offset": offset}, content=pieces()
                )
                await _parse_job(response)

            await self._through_outages(send_rest)

    async def start_transcode(self) -> None:
        """Make the worker transcode as soon as it can, which may be during the upload."""
        await self._job_request("POST", "/v1/job/transcode")

    @property
    def is_transcoding(self) -> bool:
        job = self.state.job if self.state else None
        return job is not None and job.state == "transcoding"

    async def wait_for_transcode(self, report: Report) -> None:
        while True:
            self.changed.clear()
            job = await self.get_job()
            report(job.progress)
            if job.state == "finished":
                return
            await self.changed.wait()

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

    async def discard_job(self) -> None:
        try:
            await self._http.delete("/v1/job", timeout=5)
        except httpx.HTTPError:
            pass  # The next job replaces it.

    async def _job_request(
        self, method: str, path: str, file: FileVersion | None = None
    ) -> WorkerJob:
        body = file.model_dump() if file else None

        async def send() -> WorkerJob:
            return await _parse_job(await self._http.request(method, path, json=body))

        return await self._through_outages(send)

    async def _through_outages[T](self, action: Callable[[], Awaitable[T]]) -> T:
        while True:
            try:
                return await action()
            except httpx.TransportError as exc:
                log.warning(f"Lost connection to worker {self.name}: {exc!r}")
                await asyncio.sleep(RECONNECT_SECONDS)
                await self._wait_until_online()

    async def _wait_until_online(self) -> None:
        try:
            async with asyncio.timeout(OUTAGE_LIMIT_SECONDS):
                while not self.online:
                    self.changed.clear()
                    await self.changed.wait()
        except TimeoutError:
            raise WorkerUnavailable(f"Worker did not come back: {self.error}") from None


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
