from __future__ import annotations

import asyncio
import secrets
import shutil
from collections.abc import MutableMapping
from typing import Any

from chanx.core.authenticator import BaseAuthenticator
from chanx.core.decorators import channel
from chanx.fast_channels.websocket import AsyncJsonWebsocketConsumer

from optimizerr import PROTOCOL_VERSION
from optimizerr.config import WorkerSettings
from optimizerr.protocol import FileVersion, WorkerState, WorkerStateMessage
from optimizerr.worker.ffmpeg import SOFTWARE_ENCODER, detect_encoder
from optimizerr.worker.job import Job

HEARTBEAT_SECONDS = 30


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

    async def start(self) -> None:
        shutil.rmtree(self.jobs_dir, ignore_errors=True)
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.encoder = await asyncio.to_thread(detect_encoder)

    async def heartbeat(self) -> None:
        """Report now and then even without changes, mostly for the free disk space."""
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            await self.broadcast_state()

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
        return scope["app"].state.service.accepts(authorization)


@channel(name="worker", description="The state of the worker, for the server")
class LiveConsumer(AsyncJsonWebsocketConsumer):
    channel_layer_alias = "worker"
    groups = ["server"]
    authenticator_class = ApiKeyAuthenticator
    passthrough_events = [WorkerStateMessage]

    async def post_authentication(self) -> None:
        await self.send_message(self.scope["app"].state.service.state_message())
