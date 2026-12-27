from __future__ import annotations

import asyncio
import secrets
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.requests import ClientDisconnect

from optimizerr import PROTOCOL_VERSION, __version__
from optimizerr.config import WorkerSettings
from optimizerr.protocol import WorkerJob, WorkerStatus
from optimizerr.worker.ffmpeg import SOFTWARE_ENCODER, detect_encoder
from optimizerr.worker.job import Job


def create_worker_app(settings: WorkerSettings) -> FastAPI:
    """The worker HTTP API. A worker holds one job at a time and forgets it on restart."""
    jobs_dir = settings.worker_work_dir / "jobs"
    encoder = SOFTWARE_ENCODER
    job: Job | None = None

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        nonlocal encoder
        shutil.rmtree(jobs_dir, ignore_errors=True)
        jobs_dir.mkdir(parents=True, exist_ok=True)
        encoder = await asyncio.to_thread(detect_encoder)
        yield
        await discard_job()

    def require_api_key(authorization: str = Header("")) -> None:
        expected = f"Bearer {settings.worker_api_key}"
        if not secrets.compare_digest(authorization.encode(), expected.encode()):
            raise HTTPException(401, "Invalid or missing API key")

    app = FastAPI(
        lifespan=lifespan,
        dependencies=[Depends(require_api_key)],
        openapi_url=None,  # The docs would not require the API key.
    )

    def current_job() -> Job:
        if job is None:
            raise HTTPException(404, "Worker has no job")
        return job

    @app.get("/v1/status")
    async def get_status() -> WorkerStatus:
        return WorkerStatus(
            protocol_version=PROTOCOL_VERSION,
            encoder=encoder.name,
            free_disk_bytes=shutil.disk_usage(jobs_dir).free,
        )

    @app.post("/v1/job")
    async def start_job() -> WorkerJob:
        """Start an empty job, replacing whatever the worker was doing."""
        nonlocal job
        await discard_job()
        job = Job(jobs_dir, encoder)
        return job.to_contract()

    @app.get("/v1/job")
    async def get_job() -> WorkerJob:
        return current_job().to_contract()

    @app.put("/v1/job/source")
    async def upload_source(offset: int, request: Request) -> WorkerJob:
        receiving = current_job()
        try:
            await receiving.receive(offset, request.stream())
        except ClientDisconnect:
            pass  # The server continues the upload when it is back.
        return receiving.to_contract()

    @app.post("/v1/job/transcode")
    async def start_transcode() -> WorkerJob:
        current_job().start_transcode()
        return current_job().to_contract()

    @app.get("/v1/job/result")
    async def download_result() -> FileResponse:
        if current_job().state != "finished":
            raise HTTPException(409, "The transcode has not finished")
        return FileResponse(current_job().result)

    @app.delete("/v1/job", status_code=204)
    async def discard_job() -> None:
        nonlocal job
        if job is not None:
            discarded, job = job, None
            await discarded.discard()

    return app
