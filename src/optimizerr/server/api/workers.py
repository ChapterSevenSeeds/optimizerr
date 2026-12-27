from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response

from optimizerr import PROTOCOL_VERSION
from optimizerr.db import DatabaseManager
from optimizerr.db.models import Worker
from optimizerr.server.dependencies import get_db, get_orchestrator
from optimizerr.server.orchestrator import Orchestrator
from optimizerr.server.worker_client import WorkerClientError
from optimizerr.shared.models import (
    WorkerContract,
    WorkerCreate,
    WorkerTestResult,
    WorkerUpdate,
)

router = APIRouter(prefix="/api")


def validate_worker_url(url: str) -> str:
    normalized = url.strip().rstrip("/")
    if not (normalized.startswith("http://") or normalized.startswith("https://")):
        raise HTTPException(
            status_code=422, detail="Worker URL must start with http:// or https://"
        )
    return normalized


@router.get(
    "/workers",
    operation_id="listWorkers",
    response_model=list[WorkerContract],
)
async def list_workers(
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> list[WorkerContract]:
    return [
        orchestrator.worker_contract(runtime)
        for runtime in orchestrator.workers.values()
    ]


@router.post(
    "/workers",
    operation_id="createWorker",
    response_model=WorkerContract,
    status_code=201,
)
async def create_worker(
    payload: WorkerCreate,
    db: DatabaseManager = Depends(get_db),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> WorkerContract:
    url = validate_worker_url(payload.url)
    async with db.session() as session:
        worker = Worker(
            name=payload.name.strip(),
            url=url,
            api_key=payload.api_key.strip(),
            enabled=payload.enabled,
        )
        session.add(worker)
        await session.commit()
        worker_id = worker.id
    await orchestrator.sync_workers_from_db()
    runtime = orchestrator.workers[worker_id]
    return orchestrator.worker_contract(runtime)


@router.patch(
    "/workers/{worker_id}",
    operation_id="updateWorker",
    response_model=WorkerContract,
)
async def update_worker(
    worker_id: int,
    payload: WorkerUpdate,
    db: DatabaseManager = Depends(get_db),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> WorkerContract:
    async with orchestrator.worker_change(worker_id):
        async with db.session() as session:
            worker = await session.get(Worker, worker_id)
            if worker is None:
                raise HTTPException(status_code=404, detail="Worker not found")
            new_url = (
                validate_worker_url(payload.url) if payload.url is not None else worker.url
            )
            new_key = (
                payload.api_key.strip()
                if payload.api_key is not None and payload.api_key.strip()
                else worker.api_key
            )
            connection_changed = new_url != worker.url or new_key != worker.api_key
            if connection_changed:
                # Release active work through the old connection while dispatch
                # stays paused, before the new URL/key reach the database.
                await orchestrator.jobs.release_worker_attempts(
                    worker_id, f"Worker {worker.name} connection settings changed"
                )
            if payload.name is not None:
                worker.name = payload.name.strip()
            if payload.url is not None:
                worker.url = new_url
            if payload.api_key is not None and payload.api_key.strip():
                worker.api_key = new_key
            if payload.enabled is not None:
                worker.enabled = payload.enabled
            await session.commit()
    runtime = orchestrator.workers.get(worker_id)
    if runtime is None:
        raise HTTPException(status_code=404, detail="Worker not found")
    return orchestrator.worker_contract(runtime)


@router.delete(
    "/workers/{worker_id}",
    operation_id="deleteWorker",
    status_code=204,
)
async def delete_worker(
    worker_id: int,
    db: DatabaseManager = Depends(get_db),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Response:
    async with orchestrator.worker_change(worker_id):
        async with db.session() as session:
            worker = await session.get(Worker, worker_id)
            if worker is None:
                raise HTTPException(status_code=404, detail="Worker not found")
        await orchestrator.detach_worker(worker_id)
        async with db.session() as session:
            worker = await session.get(Worker, worker_id)
            if worker is not None:
                await session.delete(worker)
                await session.commit()
    return Response(status_code=204)


@router.post(
    "/workers/{worker_id}/test",
    operation_id="testWorker",
    response_model=WorkerTestResult,
)
async def test_worker(
    worker_id: int,
    db: DatabaseManager = Depends(get_db),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> WorkerTestResult:
    async with db.session() as session:
        worker = await session.get(Worker, worker_id)
        if worker is None:
            raise HTTPException(status_code=404, detail="Worker not found")
        url, api_key = worker.url, worker.api_key
    try:
        status = await orchestrator.client.get_status(url, api_key, timeout=3.0)
    except WorkerClientError as exc:
        return WorkerTestResult(ok=False, message=str(exc))
    if status.protocol_version != PROTOCOL_VERSION:
        return WorkerTestResult(
            ok=False,
            message=(
                f"Incompatible worker protocol {status.protocol_version}; "
                f"server expects {PROTOCOL_VERSION}"
            ),
            version=status.version,
            free_disk_bytes=status.free_disk_bytes,
        )
    return WorkerTestResult(
        ok=True,
        message=f"Connected to {status.worker_name} (version {status.version})",
        version=status.version,
        free_disk_bytes=status.free_disk_bytes,
    )
