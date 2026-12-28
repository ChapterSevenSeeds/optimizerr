from __future__ import annotations

import asyncio
import logging
import secrets
import shutil
from collections.abc import MutableMapping
from typing import Any

from chanx.core.authenticator import BaseAuthenticator
from chanx.core.decorators import channel
from chanx.fast_channels.websocket import AsyncJsonWebsocketConsumer

from optimizerr import PROTOCOL_VERSION, __version__
from optimizerr.config import WorkerSettings
from optimizerr.protocol import FileVersion, WorkerState, WorkerStateMessage, WorkerStats
from optimizerr.worker.ffmpeg import SOFTWARE_ENCODER, detect_encoder
from optimizerr.worker.job import Job
from optimizerr.worker.stats import read_stats

log = logging.getLogger(f"optimizerr.{__name__}")

HEARTBEAT_SECONDS = 5


class WorkerService:
    """Holds one job at a time, and tells the server about every change.

    The job stays when the server disappears, so the server can continue with it
    later. A restart of the worker itself forgets it.
    """

    def __init__(self, settings: WorkerSettings) -> None:
        self.settings = settings
        self.jobs_dir = settings.worker_work_dir / "jobs"
        self.encoder = SOFTWARE_ENCODER
        self.job: Job | None = None
        self.stats: WorkerStats | None = None

    async def start(self) -> None:
        shutil.rmtree(self.jobs_dir, ignore_errors=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(self.jobs_dir).free / 1024**3
        log.info(f"Optimizerr worker {__version__} (protocol {PROTOCOL_VERSION})")
        log.info(f"Working in {self.jobs_dir}, with {free:.0f} GiB free")
        self.encoder = await asyncio.to_thread(detect_encoder)
        log.info(f"Ready on {self.settings.worker_host}:{self.settings.worker_port}")

    async def heartbeat(self) -> None:
        """Report now and then even without changes, for the stats and the free disk space."""
        while True:
            self.stats = await asyncio.to_thread(read_stats)
            await self.broadcast_state()
            await asyncio.sleep(HEARTBEAT_SECONDS)

    def accepts(self, authorization: str) -> bool:
        expected = f"Bearer {self.settings.worker_api_key}"
        return secrets.compare_digest(authorization.encode(), expected.encode())

    def state_message(self) -> WorkerStateMessage:
        return WorkerStateMessage(
            payload=WorkerState(
                protocol_version=PROTOCOL_VERSION,
                encoder=self.encoder.name,
                free_disk_bytes=shutil.disk_usage(self.jobs_dir).free,
                job=self.job.to_contract() if self.job else None,
                stats=self.stats,
            )
        )

    async def broadcast_state(self) -> None:
        await LiveConsumer.broadcast_event(self.state_message())

    async def start_job(self, file: FileVersion) -> Job:
        """Continue with the job for this file, or replace whatever is there with a new one."""
        if self.job is None or self.job.file != file:
            await self.discard_job()
            self.job = Job(file, self.jobs_dir, self.encoder, self.broadcast_state)
            await self.broadcast_state()
        return self.job

    async def discard_job(self) -> None:
        if self.job is not None:
            job, self.job = self.job, None
            await job.discard()
            await self.broadcast_state()


class ApiKeyAuthenticator(BaseAuthenticator):
    async def authenticate(self, scope: MutableMapping[str, Any]) -> bool:
        authorization = dict(scope["headers"]).get(b"authorization", b"").decode("latin-1")
        accepted = scope["app"].state.service.accepts(authorization)
        if not accepted:
            log.warning(f"Rejected a server with the wrong API key, from {scope['client'][0]}")
        return accepted


@channel(name="worker", description="The state of the worker, for the server")
class LiveConsumer(AsyncJsonWebsocketConsumer):
    channel_layer_alias = "worker"
    groups = ["server"]
    authenticator_class = ApiKeyAuthenticator
    passthrough_events = [WorkerStateMessage]
    accepted = False

    async def post_authentication(self) -> None:
        self.accepted = True
        log.info(f"Server connected from {self.scope['client'][0]}")
        await self.send_message(self.scope["app"].state.service.state_message())

    async def websocket_disconnect(self, message: Any) -> None:
        if self.accepted:
            log.info("Server disconnected")
        await super().websocket_disconnect(message)
