from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import ColumnElement, and_, case, not_, or_, select, update

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager, Library, MediaFile, Worker
from optimizerr.server.flow import Flow
from optimizerr.server.live import LiveUpdates
from optimizerr.server.media_files import BOTTOM_OF_QUEUE, MediaFiles
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.worker_connection import (
    OUTAGE_LIMIT_SECONDS,
    WorkerConnection,
    WorkerUnavailable,
)

log = logging.getLogger(f"optimizerr.{__name__}")

# Disk space a worker needs on top of the source, mostly for the result.
SPARE_DISK_BYTES = 5 * 1024**3


class WorkerPool:
    """Follows every enabled worker, and feeds each one queued files, one at a time."""

    def __init__(
        self,
        settings: ServerSettings,
        db: DatabaseManager,
        limiter: TransferRateLimiter,
        live: LiveUpdates,
        notifications: NotificationService,
        media_files: MediaFiles,
        started: bool,
    ) -> None:
        self.settings = settings
        self.db = db
        self.limiter = limiter
        self.live = live
        self.notifications = notifications
        self.media_files = media_files
        # Workers stay connected but get no files until this is true.
        self.started = started
        # All keyed by worker ID.
        self.connections: dict[int, WorkerConnection] = {}
        self.flows: dict[int, Flow] = {}
        self._flow_tasks: dict[int, asyncio.Task[None]] = {}
        self._worker_tasks: dict[int, list[asyncio.Task[None]]] = {}
        self._closing = False

    async def open(self) -> None:
        async with self.db.session() as session:
            workers = (await session.scalars(select(Worker))).all()
        for worker in workers:
            await self.connect(worker)

    async def close(self) -> None:
        """Let go of the workers. They keep working, and the next `open` continues."""
        self._closing = True
        for worker_id in list(self._worker_tasks):
            await self.disconnect(worker_id)

    async def connect(self, worker: Worker) -> None:
        """Start using a worker, or apply its changed settings."""
        await self.disconnect(worker.id)
        if worker.enabled:
            connection = WorkerConnection(worker, self.limiter, self.live, self.notifications)
            self.connections[worker.id] = connection
            self._worker_tasks[worker.id] = [
                asyncio.create_task(self._feed(connection)),
                asyncio.create_task(connection.run()),
            ]

    async def disconnect(self, worker_id: int) -> None:
        """Stop using a worker. The file it was processing goes back to the queue."""
        for task in self._worker_tasks.pop(worker_id, []):
            await _cancel(task)
        if connection := self.connections.pop(worker_id, None):
            await connection.close()
        self.live.changed("workers")

    def start_workers(self) -> None:
        self.started = True
        self.wake()
        self.live.changed("settings")

    def wake(self) -> None:
        """Make idle workers look for a file again."""
        for connection in self.connections.values():
            connection.changed.set()

    def set_paused(self, worker_id: int, paused: bool) -> None:
        """A paused worker finishes its current file, but gets no new ones."""
        if connection := self.connections.get(worker_id):
            connection.paused = paused
            connection.changed.set()
        self.live.changed("workers")

    async def stop_flows(self, matches: Callable[[MediaFile], bool]) -> None:
        for worker_id, flow in list(self.flows.items()):
            if matches(flow.file):
                await _cancel(self._flow_tasks[worker_id])

    async def requeue_interrupted(self) -> None:
        """Queue what was processing before a restart, if no worker continued with it."""
        await asyncio.sleep(OUTAGE_LIMIT_SECONDS)
        async with self.db.session() as session:
            await session.execute(
                update(MediaFile)
                .where(MediaFile.status == "processing", MediaFile.id.not_in(self._active_ids()))
                .values(status="queued")
            )
            await session.commit()
        self.live.changed("files")
        self.wake()

    def _active_ids(self) -> list[int]:
        return [flow.file.id for flow in self.flows.values()]

    async def _feed(self, worker: WorkerConnection) -> None:
        while True:
            worker.changed.clear()
            try:
                file = await self._next_file(worker)
                if file is not None:
                    await self._process(file, worker)
                    continue
            except Exception:
                log.exception(f"Unexpected error while using worker {worker.name}")
            # Every worker reports every few seconds, so files that settle are noticed.
            await worker.changed.wait()

    async def _next_file(self, worker: WorkerConnection) -> MediaFile | None:
        if not self.started or not worker.online or worker.state is None:
            return None

        waiting = MediaFile.status.in_(["queued", "processing"])
        async with self.db.session() as session:
            query = select(Library).where(
                Library.id.in_(select(MediaFile.library_id).where(waiting))
            )
            libraries = (await session.scalars(query)).all()
        available_ids = [lib.id for lib in libraries if await asyncio.to_thread(lib.is_available)]
        if not available_ids or not await asyncio.to_thread(self.settings.output_dir.is_dir):
            return None
        available = MediaFile.library_id.in_(available_ids)

        # The worker still has a file from before the server restarted.
        if job := worker.state.job:
            file = await self._claim(
                available,
                waiting,
                MediaFile.id == job.file.file_id,
                MediaFile.id.not_in(self._active_ids()),
                MediaFile.size_bytes == job.file.size_bytes,
                MediaFile.mtime_ns == job.file.mtime_ns,
            )
            if file is None:
                # This frees its disk space, and makes the worker report its new state.
                await worker.discard_job()
            return file

        if worker.paused:
            return None

        # Files that changed very recently may still be being copied.
        settle_seconds = (await self.db.app_settings()).settle_seconds
        settled = or_(
            not_(MediaFile.needs_settle), MediaFile.updated_at <= time.time() - settle_seconds
        )
        queued = and_(MediaFile.status == "queued", settled)
        max_bytes = worker.state.free_disk_bytes - SPARE_DISK_BYTES
        file = await self._claim(available, queued, MediaFile.size_bytes <= max_bytes)
        if file is None and await self._is_any(available, queued):
            worker.error = "Not enough free disk space for the queued files"
            self.live.changed("workers")
        return file

    async def _is_any(self, *conditions: ColumnElement[bool]) -> bool:
        async with self.db.session() as session:
            return await session.scalar(select(MediaFile.id).where(*conditions).limit(1)) is not None

    async def _claim(self, *conditions: ColumnElement[bool]) -> MediaFile | None:
        """Mark the next matching file as processing, in one statement so no two workers get it."""
        next_id = (
            select(MediaFile.id)
            .where(*conditions)
            .order_by(MediaFile.queue_position)
            .limit(1)
            .scalar_subquery()
        )
        # A file that was already processing before the server restarted keeps its start time.
        started_at = case(
            (MediaFile.status == "processing", MediaFile.processing_started_at), else_=time.time()
        )
        async with self.db.session() as session:
            file_id = await session.scalar(
                update(MediaFile)
                .where(MediaFile.id == next_id)
                .values(status="processing", processing_started_at=started_at)
                .returning(MediaFile.id)
            )
            await session.commit()
            if file_id is None:
                return None
            self.live.changed("files")
            return await session.get(MediaFile, file_id)

    async def _process(self, file: MediaFile, worker: WorkerConnection) -> None:
        flow = Flow(
            file,
            worker,
            self.settings.output_dir,
            self.notifications,
            lambda: self.live.changed("workers"),
        )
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
            self.live.changed("workers")

    async def _run_flow(self, flow: Flow) -> None:
        file = flow.file
        try:
            if not await self._is_unchanged(file):
                return
            log.info(f"Starting the flow for {file.source} on worker {flow.worker.name}")
            await flow.run()
        except asyncio.CancelledError:
            if not self._closing:
                await flow.worker.discard_job()
                await self._requeue(file)
            raise
        except WorkerUnavailable as exc:
            log.warning(f"Stopped the flow for {file.source}: {exc}")
            await self._requeue(file)
        except Exception as exc:
            await flow.worker.discard_job()
            await self.media_files.mark_errored(file, exc)
        else:
            await flow.worker.discard_job()
            if await self.media_files.change_status(file.id, "processing", "finished"):
                log.info(f"Finished the flow for {file.source}")

    async def _is_unchanged(self, file: MediaFile) -> bool:
        """Compare a file with what the last scan saw. If it differs, it has to settle again."""
        changes: dict[str, Any] = {"queue_position": BOTTOM_OF_QUEUE, "needs_settle": True}
        try:
            stat = await asyncio.to_thread(file.source.stat)
        except OSError as exc:
            log.warning(f"Could not read {file.source}: {exc}")  # The next scan may remove it.
        else:
            if (stat.st_size, stat.st_mtime_ns) == (file.size_bytes, file.mtime_ns):
                return True
            changes |= {"size_bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        await self.media_files.change_status(file.id, "processing", "queued", **changes)
        return False

    async def _requeue(self, file: MediaFile) -> None:
        """Put a file back in its old place in the queue."""
        await self.media_files.change_status(
            file.id, "processing", "queued", updated_at=file.updated_at
        )
        self.wake()


async def _cancel(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.wait([task])
