from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_JOB_STATES, Job, Worker
from optimizerr.server.filesystem import as_utc
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import RuntimeState
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.models import JobContract, StatsResponseContract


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
            jobs = (
                await session.execute(
                    select(Job)
                    .options(selectinload(Job.media_file))
                    .order_by(Job.id.desc())
                )
            ).scalars().all()
            worker_rows = (await session.execute(select(Worker))).scalars().all()
            worker_names: dict[int, str] = {worker.id: worker.name for worker in worker_rows}
            contracts: list[JobContract] = []
            for job in jobs:
                media = job.media_file
                contracts.append(
                    JobContract(
                        id=job.id,
                        source_path=media.source_path,
                        display_name=Path(media.source_path).name,
                        output_path=media.output_path,
                        state=job.state,  # type: ignore[arg-type]
                        progress=self.state.progress.get(job.id)
                        if job.state in ACTIVE_JOB_STATES
                        else None,
                        worker_id=job.worker_id,
                        worker_name=worker_names.get(job.worker_id)
                        if job.worker_id is not None
                        else None,
                        processing_tries=job.processing_tries,
                        error_string=job.error_string,
                        next_retry_at=as_utc(job.next_retry_at_epoch),
                    )
                )
        return StatsResponseContract(
            generated_at=datetime.now(timezone.utc),
            revision=self.state.revision,
            transfer_limit_kbps=self.limiter.limit_kbps,
            jobs=contracts,
            workers=[
                self.worker_pool.contract(runtime)
                for runtime in self.state.workers.values()
            ],
        )
