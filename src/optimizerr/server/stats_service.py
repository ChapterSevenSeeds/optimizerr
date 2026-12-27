from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_JOB_STATES, Job, MediaFile, Worker
from optimizerr.server.filesystem import as_utc
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import RuntimeState
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.models import JobContract, StatsResponseContract

FINISHED_JOB_LIMIT = 100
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
            # Skipped and cancelled jobs are history: they still count as the
            # latest job so an older finished job never resurfaces, but they are
            # not shown on the dashboard.
            active_rows = (
                await session.execute(
                    latest_join.where(
                        Job.state.notin_(("skipped", "cancelled", "finished"))
                    ).order_by(Job.id.desc())
                )
            ).all()
            finished_rows = (
                await session.execute(
                    latest_join.where(Job.state == "finished")
                    .order_by(Job.id.desc())
                    .limit(FINISHED_JOB_LIMIT)
                )
            ).all()
            total_finished = (
                await session.execute(
                    select(func.count())
                    .select_from(Job)
                    .join(latest_ids, Job.id == latest_ids.c.max_id)
                    .where(Job.state == "finished")
                )
            ).scalar_one()
            worker_rows = (await session.execute(select(Worker))).scalars().all()
            worker_names: dict[int, str] = {worker.id: worker.name for worker in worker_rows}
            contracts: list[JobContract] = []
            for job, media in sorted(
                [*active_rows, *finished_rows],
                key=lambda pair: pair[0].id,
                reverse=True,
            ):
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
            total_finished_jobs=total_finished,
            workers=[
                self.worker_pool.contract(runtime)
                for runtime in self.state.workers.values()
            ],
        )
