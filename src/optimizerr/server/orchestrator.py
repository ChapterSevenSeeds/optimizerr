from __future__ import annotations

import asyncio
import contextlib

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.server.attempts import AttemptRunner
from optimizerr.server.job_lifecycle import JobLifecycle
from optimizerr.server.notifications import NotificationService
from optimizerr.server.publisher import ResultPublisher
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.source_monitor import SourceMonitor
from optimizerr.server.scheduler import JobScheduler
from optimizerr.server.state import AttemptRuntime, RuntimeState, WorkerRuntime
from optimizerr.server.stats_service import StatsService
from optimizerr.server.worker_client import WorkerClient
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.models import ProgressContract, StatsResponseContract, WorkerContract

class Orchestrator:
    """Composition root for the server's collaborating services.

    The orchestrator owns lifecycle (start/stop) and exposes the small API used
    by HTTP routes. Scanning, worker health, scheduling, attempt execution and
    stats aggregation live in their own focused classes.
    """

    def __init__(
        self,
        settings: ServerSettings,
        db: DatabaseManager,
        limiter: TransferRateLimiter,
        notifications: NotificationService,
    ) -> None:
        self.settings = settings
        self.db = db
        self.limiter = limiter
        self.notifications = notifications
        self.client = WorkerClient()
        self.state = RuntimeState()

        self.worker_pool = WorkerPool(
            db, settings, self.state, self.client, notifications
        )
        self.job_lifecycle = JobLifecycle(
            db, settings, self.state, self.worker_pool, notifications
        )
        self.worker_pool.on_requeue_attempt = self._requeue_attempt_from_pool
        self.publisher = ResultPublisher(
            db, self.state, self.worker_pool, self.job_lifecycle, notifications
        )

        self.attempt_runner = AttemptRunner(
            settings,
            db,
            self.state,
            self.worker_pool,
            self.job_lifecycle,
            self.publisher,
            self.client,
            limiter,
        )
        self.source_monitor = SourceMonitor(settings, db, self.state, self.job_lifecycle)
        self.scheduler = JobScheduler(
            settings,
            db,
            self.state,
            self.worker_pool,
            self.attempt_runner,
            notifications,
        )
        self.stats_service = StatsService(db, self.state, limiter, self.worker_pool)
        self._tasks: list[asyncio.Task[None]] = []

    async def _requeue_attempt_from_pool(
        self, attempt_id: str, reason: str, decrement_try: bool
    ) -> None:
        await self.job_lifecycle.requeue_attempt(
            attempt_id, reason, decrement_try=decrement_try
        )

    @property
    def workers(self) -> dict[int, WorkerRuntime]:
        return self.state.workers

    @property
    def active_attempts(self) -> dict[str, AttemptRuntime]:
        return self.state.active_attempts

    @property
    def progress(self) -> dict[int, ProgressContract | None]:
        return self.state.progress

    async def start(self) -> None:
        await self.worker_pool.sync_from_db()
        await self.attempt_runner.recover_active_attempts()
        self._tasks = [
            asyncio.create_task(self.source_monitor.loop(), name="source-monitor"),
            asyncio.create_task(self.worker_pool.health_loop(), name="worker-health"),
            asyncio.create_task(self.scheduler.loop(), name="scheduler"),
            asyncio.create_task(self.worker_pool.reaper_loop(), name="reaper"),
        ]

    async def stop(self) -> None:
        self.state.stopping = True
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        attempt_tasks = [
            ar.task for ar in self.state.active_attempts.values() if ar.task is not None
        ]
        for task in attempt_tasks:
            task.cancel()
        for task in [*tasks, *attempt_tasks]:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self.scheduler.shutdown()
        await self.client.close()

    def touch(self) -> None:
        self.state.touch()

    async def sync_workers_from_db(self) -> None:
        await self.worker_pool.sync_from_db()

    async def detach_worker(self, worker_id: int) -> None:
        await self.worker_pool.detach_worker(worker_id)

    async def retry_job(self, job_id: int) -> bool:
        return await self.job_lifecycle.retry_job(job_id)

    async def scan_once(self) -> int:
        return await self.source_monitor.scan_once()

    def worker_contract(self, runtime: WorkerRuntime) -> WorkerContract:
        return self.worker_pool.contract(runtime)

    async def build_stats(self) -> StatsResponseContract:
        return await self.stats_service.build_stats()
