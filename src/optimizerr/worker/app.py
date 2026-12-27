from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.requests import ClientDisconnect

from optimizerr.config import WorkerSettings
from optimizerr.live import register_live_channel
from optimizerr.protocol import FileVersion, WorkerJob
from optimizerr.worker.job import Job
from optimizerr.worker.service import LiveConsumer, WorkerService

log = logging.getLogger(f"optimizerr.{__name__}")


def create_worker_app(settings: WorkerSettings) -> FastAPI:
    """The worker API: commands and files over HTTP, state changes over a WebSocket."""
    service = WorkerService(settings)
    register_live_channel("worker")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        await service.start()
        heartbeat = asyncio.create_task(service.heartbeat())
        yield
        heartbeat.cancel()
        await service.discard_job()

    def require_api_key(authorization: str = Header("")) -> None:
        if not service.accepts(authorization):
            raise HTTPException(401, "Invalid or missing API key")

    def current_job() -> Job:
        if service.job is None:
            raise HTTPException(404, "Worker has no job")
        return service.job

    app = FastAPI(
        lifespan=lifespan,
        dependencies=[Depends(require_api_key)],
        openapi_url=None,  # The docs would not require the API key.
    )
    app.state.service = service
    app.router.add_websocket_route("/v1/live", LiveConsumer.as_asgi())

    @app.post("/v1/job")
    async def start_job(file: FileVersion) -> WorkerJob:
        return (await service.start_job(file)).to_contract()

    @app.get("/v1/job")
    async def get_job() -> WorkerJob:
        return current_job().to_contract()

    @app.put("/v1/job/source")
    async def upload_source(offset: int, request: Request) -> WorkerJob:
        job = current_job()
        try:
            await job.receive(offset, request.stream())
        except ClientDisconnect:
            # The server continues the upload when it is back.
            log.warning(f"The upload of {job.file.name} was interrupted")
        return job.to_contract()

    @app.post("/v1/job/transcode")
    async def start_transcode() -> WorkerJob:
        job = current_job()
        job.start_transcode()
        return job.to_contract()

    @app.get("/v1/job/result")
    async def download_result() -> FileResponse:
        job = current_job()
        if job.state != "finished":
            raise HTTPException(409, "The transcode has not finished")
        log.info(f"Sending the result of {job.file.name}")
        return FileResponse(job.result)

    @app.delete("/v1/job", status_code=204)
    async def discard_job() -> None:
        await service.discard_job()

    return app
