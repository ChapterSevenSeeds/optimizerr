from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from optimizerr.db import Worker
from optimizerr.protocol import WorkerStats
from optimizerr.server.services import Services, ServicesDep

router = APIRouter()


class WorkerInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(pattern=r"^https?://[^/\s]+")
    # Omit it to keep the current key when updating.
    api_key: str | None = None
    enabled: bool = False


class WorkerJobInfo(BaseModel):
    path: str
    size_bytes: int
    step: str
    progress: float
    eta_seconds: float | None


class WorkerInfo(BaseModel):
    id: int
    name: str
    url: str
    enabled: bool
    paused: bool
    online: bool
    error: str | None
    encoder: str | None
    free_disk_bytes: int | None
    stats: WorkerStats | None
    job: WorkerJobInfo | None


def to_info(worker: Worker, services: Services) -> WorkerInfo:
    connection = services.pool.connections.get(worker.id)
    state = connection.state if connection else None
    flow = services.pool.flows.get(worker.id)
    return WorkerInfo(
        id=worker.id,
        name=worker.name,
        url=worker.url,
        enabled=worker.enabled,
        paused=worker.paused,
        online=connection is not None and connection.online,
        error=connection.error if connection else None,
        encoder=state.encoder if state else None,
        free_disk_bytes=state.free_disk_bytes if state else None,
        stats=state.stats if state else None,
        job=WorkerJobInfo(
            path=str(flow.file.source),
            size_bytes=flow.file.size_bytes,
            step=flow.step,
            progress=flow.progress,
            eta_seconds=flow.eta_seconds,
        )
        if flow
        else None,
    )


@router.get("/workers")
async def list_workers(services: ServicesDep) -> list[WorkerInfo]:
    async with services.db.session() as session:
        workers = (await session.scalars(select(Worker).order_by(Worker.name))).all()
    return [to_info(worker, services) for worker in workers]


@router.post("/workers")
async def create_worker(worker_input: WorkerInput, services: ServicesDep) -> WorkerInfo:
    if not worker_input.api_key:
        raise HTTPException(422, "An API key is required")
    worker = Worker(**worker_input.model_dump(), paused=False)
    async with services.db.session() as session:
        session.add(worker)
        await session.commit()
    await services.pool.connect(worker)
    return to_info(worker, services)


@router.post("/workers/start", status_code=204)
async def start_workers(services: ServicesDep) -> None:
    """Start handing out files, if that did not happen automatically."""
    services.pool.start_workers()


@router.put("/workers/{worker_id}")
async def update_worker(
    worker_id: int, worker_input: WorkerInput, services: ServicesDep
) -> WorkerInfo:
    async with services.db.session() as session:
        worker = await session.get(Worker, worker_id)
        if worker is None:
            raise HTTPException(404, "Worker not found")
        worker.name = worker_input.name
        worker.url = worker_input.url
        worker.api_key = worker_input.api_key or worker.api_key
        worker.enabled = worker_input.enabled
        await session.commit()
    await services.pool.connect(worker)
    return to_info(worker, services)


@router.post("/workers/{worker_id}/pause", status_code=204)
async def pause_worker(worker_id: int, services: ServicesDep) -> None:
    """Let a worker finish its current file, and give it no new ones."""
    await _set_paused(worker_id, True, services)


@router.post("/workers/{worker_id}/resume", status_code=204)
async def resume_worker(worker_id: int, services: ServicesDep) -> None:
    await _set_paused(worker_id, False, services)


async def _set_paused(worker_id: int, paused: bool, services: Services) -> None:
    async with services.db.session() as session:
        worker = await session.get(Worker, worker_id)
        if worker is None:
            raise HTTPException(404, "Worker not found")
        worker.paused = paused
        await session.commit()
    services.pool.set_paused(worker_id, paused)


@router.delete("/workers/{worker_id}", status_code=204)
async def delete_worker(worker_id: int, services: ServicesDep) -> None:
    async with services.db.session() as session:
        worker = await session.get(Worker, worker_id)
        if worker is None:
            raise HTTPException(404, "Worker not found")
        await session.delete(worker)
        await session.commit()
    await services.pool.disconnect(worker_id)
