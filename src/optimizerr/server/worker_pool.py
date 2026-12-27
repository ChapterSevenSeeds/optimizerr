from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable

from sqlalchemy import select, update

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager, Library, MediaFile, Worker
from optimizerr.server.flow import Flow
from optimizerr.server.media_files import change_status, mark_errored
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.worker_connection import WorkerConnection, WorkerUnavailable

log = logging.getLogger(f"optimizerr.{__name__}")

POLL_SECONDS = 2
# Disk space a worker needs on top of the source, mostly for the result.
SPARE_DISK_BYTES = 5 * 1024**3


class WorkerPool:
    """Runs one loop per enabled worker, which feeds it queued files one at a time."""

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
        # All keyed by worker ID.
        self.connections: dict[int, WorkerConnection] = {}
        self.flows: dict[int, Flow] = {}
        self._flow_tasks: dict[int, asyncio.Task[None]] = {}
        self._loops: dict[int, asyncio.Task[None]] = {}

    async def start(self) -> None:
        async with self.db.session() as session:
            # Flows do not survive a server restart; their files start over.
            await session.execute(
                update(MediaFile).where(MediaFile.status == "processing").values(status="queued")
            )
            await session.commit()
            workers = (await session.scalars(select(Worker))).all()
        for worker in workers:
            await self.connect(worker)

    async def stop(self) -> None:
        for worker_id in list(self._loops):
            await self.disconnect(worker_id)

    async def connect(self, worker: Worker) -> None:
        """Start using a worker, or apply its changed settings."""
        await self.disconnect(worker.id)
        if worker.enabled:
            connection = WorkerConnection(worker, self.limiter)
            self.connections[worker.id] = connection
            self._loops[worker.id] = asyncio.create_task(self._feed(connection))

    async def disconnect(self, worker_id: int) -> None:
        """Stop using a worker. The file it was processing goes back to the queue."""
        loop = self._loops.pop(worker_id, None)
        if loop is not None:
            await _cancel(loop)
            await self.connections.pop(worker_id).close()

    async def stop_flows(self, matches: Callable[[MediaFile], bool]) -> None:
        for worker_id, flow in list(self.flows.items()):
            if matches(flow.file):
                await _cancel(self._flow_tasks[worker_id])

    async def _feed(self, worker: WorkerConnection) -> None:
        while True:
            try:
                file = await self._next_file(worker)
                if file is not None:
                    await self._process(file, worker)
                    continue
            except Exception:
                log.exception(f"Unexpected error while using worker {worker.name}")
            await asyncio.sleep(POLL_SECONDS)

    async def _next_file(self, worker: WorkerConnection) -> MediaFile | None:
        was_online = worker.online
        usable = await worker.refresh()
        if worker.online != was_online:
            state = "online" if worker.online else "offline"
            log.info(f"Worker {worker.name} is {state}")
            self.notifications.notify(f"Worker {state}", f"Worker {worker.name} is {state}.")
        if not usable or worker.status is None:
            return None

        async with self.db.session() as session:
            libraries = (await session.scalars(
                select(Library).where(
                    Library.id.in_(select(MediaFile.library_id).where(MediaFile.status == "queued"))
                )
            )).all()
        available_ids = [lib.id for lib in libraries if await asyncio.to_thread(lib.is_available)]
        if not available_ids or not await asyncio.to_thread(self.settings.output_dir.is_dir):
            return None

        file = await self._claim(available_ids, worker.status.free_disk_bytes - SPARE_DISK_BYTES)
        if file is None:
            worker.error = "Not enough free disk space for the queued files"
        return file

    async def _claim(self, library_ids: list[int], max_bytes: int) -> MediaFile | None:
        """Mark the next queued file as processing, in one statement so no two workers get it."""
        next_id = (
            select(MediaFile.id)
            .where(
                MediaFile.status == "queued",
                MediaFile.library_id.in_(library_ids),
                MediaFile.size_bytes <= max_bytes,
            )
            .order_by(MediaFile.updated_at, MediaFile.id)
            .limit(1)
            .scalar_subquery()
        )
        async with self.db.session() as session:
            file_id = await session.scalar(
                update(MediaFile)
                .where(MediaFile.id == next_id)
                .values(status="processing")
                .returning(MediaFile.id)
            )
            await session.commit()
            return await session.get(MediaFile, file_id) if file_id is not None else None

    async def _process(self, file: MediaFile, worker: WorkerConnection) -> None:
        flow = Flow(file, worker, self.settings.output_dir)
        # A separate task, so one flow can be stopped without stopping the worker's loop.
        task = asyncio.create_task(self._run_flow(flow))
        self.flows[worker.id] = flow
        self._flow_tasks[worker.id] = task
        try:
            await asyncio.wait([task])
        finally:
            await _cancel(task)
            del self.flows[worker.id]
            del self._flow_tasks[worker.id]

    async def _run_flow(self, flow: Flow) -> None:
        file = flow.file
        log.info(f"Optimizing {file.source} on worker {flow.worker.name}")
        self.notifications.notify(
            "Optimization started", f"Optimizing {file.source} on worker {flow.worker.name}."
        )
        try:
            await flow.run()
        except (WorkerUnavailable, asyncio.CancelledError) as exc:
            log.warning(f"Stopped optimizing {file.source}: {str(exc) or 'cancelled'}")
            # Keeps its place in the queue.
            await change_status(
                self.db, file.id, "processing", "queued", updated_at=file.updated_at
            )
            if isinstance(exc, asyncio.CancelledError):
                raise
        except Exception as exc:
            await mark_errored(self.db, self.notifications, file, exc)
        else:
            if await change_status(self.db, file.id, "processing", "finished"):
                log.info(f"Finished optimizing {file.source}")
                self.notifications.notify(
                    "Optimization finished", f"Finished optimizing {file.source}."
                )


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.wait([task])
