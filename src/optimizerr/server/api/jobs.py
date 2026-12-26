from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from optimizerr.db import DatabaseManager
from optimizerr.db.models import Job, MediaFile
from optimizerr.server.dependencies import get_db, get_orchestrator
from optimizerr.server.filesystem import as_utc
from optimizerr.server.orchestrator import Orchestrator
from optimizerr.server.state import RuntimeState
from optimizerr.server.stats_service import processing_tries
from optimizerr.shared.models import JobContract, MessageResponse

router = APIRouter(prefix="/api")


@router.post(
    "/jobs/{job_id}/retry",
    operation_id="retryJob",
    response_model=MessageResponse,
)
async def retry_job(
    job_id: int,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> MessageResponse:
    if not await orchestrator.retry_job(job_id):
        raise HTTPException(status_code=409, detail="Job is not in a failed state")
    return MessageResponse(message="Job queued for retry")


@router.get(
    "/jobs/{job_id}",
    operation_id="getJob",
    response_model=JobContract,
)
async def get_job(
    job_id: int,
    db: DatabaseManager = Depends(get_db),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobContract:
    async with db.session() as session:
        job = await session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        media = await session.get(MediaFile, job.file_id)
        if media is None:
            raise HTTPException(status_code=404, detail="Job not found")
        state: RuntimeState = orchestrator.state
        worker = state.workers.get(job.worker_id) if job.worker_id is not None else None
        return JobContract(
            id=job.id,
            source_path=media.source_path,
            display_name=Path(media.source_path).name,
            output_path=job.output_path,
            state=job.state,  # type: ignore[arg-type]
            progress=state.progress.get(job.id),
            worker_id=job.worker_id,
            worker_name=worker.name if worker is not None else None,
            processing_tries=processing_tries(job),
            error_string=job.error_string,
            next_retry_at=as_utc(job.run_after_epoch)
            if job.state in ("failed", "blocked")
            else None,
            file_revision=job.file_revision,
            file_id=job.file_id,
        )
