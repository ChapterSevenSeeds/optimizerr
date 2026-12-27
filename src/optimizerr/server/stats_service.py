from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import case, func, select

from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_JOB_STATES, Job, MediaFile, Worker
from optimizerr.server.filesystem import as_utc
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import RuntimeState
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.models import JobContract, StatsResponseContract

FINISHED_JOB_LIMIT = 100
QUEUED_JOB_LIMIT = 100
ERRORED_JOB_LIMIT = 100
ACTIVE_OR_FINISHED = (*ACTIVE_JOB_STATES, "finished")


def processing_tries(job: Job) -> int:
    """Number of tries including the one currently running or that succeeded.

    Failure count itself only increases on real failures (probe errors and
    ffmpeg/worker failures); transport hiccups are released without counting.
    """
    if job.state in ACTIVE_OR_FINISHED:
        return job.failure_count + 1
    return job.failure_count


class StatsService:
    """Builds the frontend stats/contracts snapshot from the database and runtime state."""

    def __init__(
        self,
        db: DatabaseManager,
        state: RuntimeState,
        limiter: TransferRateLimiter,
        worker_pool: WorkerPool,
    ) -> None:
        self.db = db
        self.state = state
        self.limiter = limiter
        self.worker_pool = worker_pool

    async def build_stats(self) -> StatsResponseContract:
        async with self.db.session() as session:
            latest_ids = (
                select(func.max(Job.id).label("max_id"))
                .join(MediaFile, Job.file_id == MediaFile.id)
                .where(MediaFile.deleted_at_epoch.is_(None))
                .group_by(Job.file_id)
                .subquery()
            )
            latest_join = (
                select(Job, MediaFile)
                .join(latest_ids, Job.id == latest_ids.c.max_id)
                .join(MediaFile, Job.file_id == MediaFile.id)
            )
            active_rows = (
                await session.execute(
                    latest_join.where(Job.state.in_(ACTIVE_JOB_STATES)).order_by(
                        Job.id.desc()
                    )
                )
            ).all()
            queued_rows = (
                await session.execute(
                    latest_join.where(Job.state.in_(("queued", "pending")))
                    .order_by(
                        case((Job.state == "queued", 0), else_=1),
                        Job.id.asc(),
                    )
                    .limit(QUEUED_JOB_LIMIT)
                )
            ).all()
            errored_rows = (
                await session.execute(
                    latest_join.where(Job.state.in_(("failed", "blocked")))
                    .order_by(
                        case((Job.state == "failed", 0), else_=1),
                        Job.updated_at_epoch.desc(),
                        Job.id.desc(),
                    )
                    .limit(ERRORED_JOB_LIMIT)
                )
            ).all()
            finished_rows = (
                await session.execute(
                    latest_join.where(Job.state == "finished")
                    .order_by(Job.updated_at_epoch.desc(), Job.id.desc())
                    .limit(FINISHED_JOB_LIMIT)
                )
            ).all()
            state_totals: dict[str, int] = {}
            for job_state, count in (
                await session.execute(
                    select(Job.state, func.count())
                    .join(latest_ids, Job.id == latest_ids.c.max_id)
                    .group_by(Job.state)
                )
            ).all():
                state_totals[str(job_state)] = int(count)
            worker_rows = (await session.execute(select(Worker))).scalars().all()
            worker_names: dict[int, str] = {worker.id: worker.name for worker in worker_rows}
            contracts: list[JobContract] = []
            for job, media in [
                *active_rows,
                *queued_rows,
                *errored_rows,
                *finished_rows,
            ]:
                contracts.append(
                    JobContract(
                        id=job.id,
                        source_path=media.source_path,
                        display_name=Path(media.source_path).name,
                        output_path=job.output_path,
                        state=job.state,  # type: ignore[arg-type]
                        progress=self.state.progress.get(job.id)
                        if job.state in ACTIVE_JOB_STATES
                        else None,
                        worker_id=job.worker_id,
                        worker_name=worker_names.get(job.worker_id)
                        if job.worker_id is not None
                        else None,
                        processing_tries=processing_tries(job),
                        error_string=job.error_string,
                        next_retry_at=as_utc(job.run_after_epoch)
                        if job.state in ("failed", "blocked")
                        else None,
                        file_revision=job.file_revision,
                        file_id=job.file_id,
                    )
                )
        return StatsResponseContract(
            generated_at=datetime.now(timezone.utc),
            transfer_limit_kbps=self.limiter.limit_kbps,
            jobs=contracts,
            total_finished_jobs=state_totals.get("finished", 0),
            total_queued_jobs=state_totals.get("queued", 0) + state_totals.get("pending", 0),
            total_errored_jobs=state_totals.get("failed", 0) + state_totals.get("blocked", 0),
            workers=[
                self.worker_pool.contract(runtime)
                for runtime in self.state.workers.values()
            ],
        )
