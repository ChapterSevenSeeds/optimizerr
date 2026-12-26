from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from optimizerr.server.dependencies import get_orchestrator
from optimizerr.server.orchestrator import Orchestrator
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
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> JobContract:
    stats = await orchestrator.build_stats()
    for job in stats.jobs:
        if job.id == job_id:
            return job
    raise HTTPException(status_code=404, detail="Job not found")
