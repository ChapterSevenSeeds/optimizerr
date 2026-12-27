from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import Library
from optimizerr.server.file_scanner import FileScanner
from optimizerr.server.job_manager import JobManager
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import RuntimeState, WorkerRuntime
from optimizerr.server.stats_service import StatsService
from optimizerr.server.storage import (
    LibraryInfo,
    StorageConfig,
    StorageError,
    check_directory,
    paths_overlap,
    validate_library_name,
)
from optimizerr.server.worker_client import WorkerClient
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.models import StatsResponseContract, WorkerContract


class Orchestrator:
    """Composition root for the server's collaborating services.

    FileScanner writes file facts, JobManager is the single writer of job state
    and runs the scheduler loop, JobRunner executes attempts, WorkerPool tracks
    worker health, and StatsService builds the API snapshot.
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
        self.storage = StorageConfig()
        self.worker_pool = WorkerPool(db, settings, self.state, self.client, notifications)
        self.jobs = JobManager(
            settings,
            db,
            self.state,
            self.storage,
            self.worker_pool,
            notifications,
            self.client,
            limiter,
        )
        self.worker_pool.on_workers_changed = self.jobs.wake
        self.scanner = FileScanner(
            settings, db, self.state, self.storage, self.jobs
        )
        self.stats_service = StatsService(db, self.state, limiter, self.worker_pool)
        self.storage_lock = asyncio.Lock()
        self.worker_change_lock = asyncio.Lock()
        self._tasks: list[asyncio.Task[None]] = []

    @property
    def workers(self) -> dict[int, WorkerRuntime]:
        return self.state.workers

    async def start(self) -> None:
        await self.storage.load(self.db)
        await self.worker_pool.sync_from_db()
        await self.jobs.recover()
        self._tasks = [
            asyncio.create_task(self.scanner.loop(), name="file-scanner"),
            asyncio.create_task(self.jobs.loop(), name="job-manager"),
            asyncio.create_task(self.worker_pool.health_loop(), name="worker-health"),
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
        await self.jobs.shutdown()
        await self.client.close()

    async def sync_workers_from_db(self) -> None:
        await self.worker_pool.sync_from_db()

    async def detach_worker(self, worker_id: int) -> None:
        await self.jobs.worker_removed(worker_id)

    @contextlib.asynccontextmanager
    async def worker_change(self, worker_id: int) -> AsyncIterator[None]:
        """Serialize worker edits and keep the worker undispatchable throughout."""
        async with self.worker_change_lock:
            async with self.state.state_lock:
                runtime = self.state.workers.get(worker_id)
                if runtime is not None:
                    runtime.updating = True
            try:
                yield
            finally:
                try:
                    await self.worker_pool.sync_from_db()
                finally:
                    async with self.state.state_lock:
                        runtime = self.state.workers.get(worker_id)
                        if runtime is not None:
                            runtime.updating = False
                    self.jobs.wake()

    async def retry_job(self, job_id: int) -> bool:
        return await self.jobs.retry_job(job_id)

    async def scan_once(self) -> int:
        return await self.scanner.scan_once()

    async def add_library(self, raw_path: str, raw_name: str | None) -> LibraryInfo:
        async with self.storage_lock:
            resolved = await asyncio.to_thread(check_directory, raw_path, "Library path")
            name = validate_library_name(raw_name, resolved)
            existing = list(self.storage.libraries.values())
            if any(info.name.casefold() == name.casefold() for info in existing):
                raise StorageError(f"A library named '{name}' already exists")
            for info in existing:
                if paths_overlap(resolved, info.path):
                    raise StorageError(f"Library path overlaps library '{info.name}'")
            output_dir = self.storage.output_dir
            if output_dir is not None and paths_overlap(resolved, output_dir):
                raise StorageError("Library path must not overlap the output directory")
            async with self.state.state_lock:
                async with self.db.session() as session:
                    row = Library(name=name, path=str(resolved))
                    session.add(row)
                    try:
                        await session.commit()
                    except IntegrityError as exc:
                        raise StorageError(f"A library named '{name}' already exists") from exc
                    await session.refresh(row)
                    info = LibraryInfo(id=row.id, name=row.name, path=Path(row.path))
                self.storage.libraries[info.id] = info
        self.scanner.request_scan()
        self.jobs.wake()
        return info

    async def remove_library(self, library_id: int) -> bool:
        async with self.storage_lock:
            return await self.jobs.remove_library(library_id)

    async def set_output_dir(self, raw_path: str) -> Path:
        async with self.storage_lock:
            resolved = await asyncio.to_thread(
                check_directory, raw_path, "Output directory", writable=True
            )
            for info in self.storage.libraries.values():
                if paths_overlap(resolved, info.path):
                    raise StorageError(
                        f"Output directory must not overlap library '{info.name}'"
                    )
            if self.storage.output_dir == resolved:
                return resolved
            await self.jobs.change_output_dir(resolved)
            return resolved

    def worker_contract(self, runtime: WorkerRuntime) -> WorkerContract:
        return self.worker_pool.contract(runtime)

    async def build_stats(self) -> StatsResponseContract:
        return await self.stats_service.build_stats()
