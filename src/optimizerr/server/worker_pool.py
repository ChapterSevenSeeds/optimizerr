from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone

from sqlalchemy import select

from optimizerr import PROTOCOL_VERSION
from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import Worker
from optimizerr.server.notifications import NotificationService
from optimizerr.server.state import AttemptRequeue, RuntimeState, WorkerRuntime
from optimizerr.server.worker_client import (
    WorkerAuthError,
    WorkerClient,
    WorkerClientError,
)
from optimizerr.shared.models import WorkerContract

log = logging.getLogger(f"optimizerr.{__name__}")

RequeueCallback = Callable[[str, str, bool], Awaitable[None]]


class WorkerPool:
    """Tracks registered workers, their health, and their HTTP connections."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: ServerSettings,
        state: RuntimeState,
        client: WorkerClient,
        notifications: NotificationService,
    ) -> None:
        self.db = db
        self.settings = settings
        self.state = state
        self.client = client
        self.notifications = notifications
        self.on_requeue_attempt: RequeueCallback | None = None

    @property
    def workers(self) -> dict[int, WorkerRuntime]:
        return self.state.workers

    def get(self, worker_id: int) -> WorkerRuntime | None:
        return self.state.workers.get(worker_id)

    def runtime_for(self, worker_id: int) -> WorkerRuntime:
        runtime = self.state.workers.get(worker_id)
        if runtime is None:
            raise AttemptRequeue("Worker no longer exists")
        return runtime

    async def sync_from_db(self) -> None:
        async with self.db.session() as session:
            rows = (await session.execute(select(Worker).order_by(Worker.id))).scalars().all()
        seen: set[int] = set()
        for row in rows:
            seen.add(row.id)
            runtime = self.state.workers.get(row.id)
            if runtime is None:
                self.state.workers[row.id] = WorkerRuntime(
                    id=row.id,
                    name=row.name,
                    url=row.url,
                    api_key=row.api_key,
                    enabled=row.enabled,
                )
            else:
                runtime.name = row.name
                runtime.url = row.url
                runtime.api_key = row.api_key
                runtime.enabled = row.enabled
        missing = [worker_id for worker_id in self.state.workers if worker_id not in seen]
        for worker_id in missing:
            await self._detach_worker_runtime(worker_id)

    async def _requeue_for_worker(self, attempt_id: str, reason: str) -> None:
        if self.on_requeue_attempt is None:
            log.error(f"Cannot requeue attempt {attempt_id}: no requeue callback configured")
            return
        await self.on_requeue_attempt(attempt_id, reason, True)

    async def _detach_worker_runtime(self, worker_id: int) -> None:
        self.state.workers.pop(worker_id, None)
        attempts = [
            ar.attempt_id
            for ar in list(self.state.active_attempts.values())
            if ar.worker_id == worker_id
        ]
        for attempt_id in attempts:
            await self._requeue_for_worker(attempt_id, "Worker was removed")

    async def detach_worker(self, worker_id: int) -> None:
        """Called before deleting a worker row; requeues work assigned to it."""
        await self._detach_worker_runtime(worker_id)

    async def delete_job(self, worker_id: int, attempt_id: str) -> None:
        runtime = self.state.workers.get(worker_id)
        if runtime is None:
            return
        await self.client.delete_job(runtime.url, runtime.api_key, attempt_id)

    async def health_loop(self) -> None:
        while not self.state.stopping:
            try:
                await self.sync_from_db()
                worker_ids = list(self.state.workers)
                if worker_ids:
                    await asyncio.gather(
                        *(self._poll_worker(worker_id) for worker_id in worker_ids),
                        return_exceptions=False,
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Worker health poll failed")
            await asyncio.sleep(self.settings.worker_poll_interval_seconds)

    async def _poll_worker(self, worker_id: int) -> None:
        runtime = self.state.workers.get(worker_id)
        if runtime is None:
            return
        try:
            status = await self.client.get_status(runtime.url, runtime.api_key, timeout=2.0)
        except (WorkerAuthError, WorkerClientError) as exc:
            runtime.last_error = str(exc)
            return
        was_online = runtime.online
        runtime.online = True
        runtime.last_ok = time.monotonic()
        runtime.last_seen_at = datetime.now(timezone.utc)
        runtime.status = status
        runtime.last_error = None
        runtime.protocol_ok = status.protocol_version == PROTOCOL_VERSION
        if not runtime.protocol_ok:
            runtime.last_error = (
                f"Incompatible worker protocol {status.protocol_version}; "
                f"server expects {PROTOCOL_VERSION}"
            )
        if not was_online:
            log.info(f"Worker online: {runtime.name} ({runtime.url})")
            self.notifications.notify(
                "Worker online",
                f"Worker {runtime.name} is online (version {status.version}).",
            )
        # Clean up jobs the worker still has that the server no longer owns.
        if status.job is not None:
            attempt_id = status.job.attempt_id
            if attempt_id not in self.state.active_attempts:
                await self.client.delete_job(runtime.url, runtime.api_key, attempt_id)
        self.state.touch()

    async def reaper_loop(self) -> None:
        while not self.state.stopping:
            try:
                now = time.monotonic()
                for runtime in list(self.state.workers.values()):
                    if (
                        runtime.online
                        and runtime.last_ok is not None
                        and now - runtime.last_ok > self.settings.worker_offline_threshold_seconds
                    ):
                        runtime.online = False
                        log.warning(f"Worker offline: {runtime.name} ({runtime.url})")
                        self.notifications.notify(
                            "Worker offline",
                            f"Worker {runtime.name} has not responded and is now offline.",
                        )
                        self.state.touch()
                for runtime in list(self.state.workers.values()):
                    reference = runtime.last_ok if runtime.last_ok is not None else runtime.created_mono
                    offline_since = reference + self.settings.worker_offline_threshold_seconds
                    if runtime.online or now - offline_since <= self.settings.worker_offline_grace_seconds:
                        continue
                    assigned = [
                        ar.attempt_id
                        for ar in list(self.state.active_attempts.values())
                        if ar.worker_id == runtime.id
                    ]
                    for attempt_id in assigned:
                        await self._requeue_for_worker(
                            attempt_id, f"Worker {runtime.name} became unreachable"
                        )
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Worker reaper failed")
            await asyncio.sleep(0.2)

    def contract(self, runtime: WorkerRuntime) -> WorkerContract:
        current_job_id: int | None = None
        for ar in self.state.active_attempts.values():
            if ar.worker_id == runtime.id:
                current_job_id = ar.job_id
                break
        status = runtime.status
        return WorkerContract(
            id=runtime.id,
            name=runtime.name,
            url=runtime.url,
            enabled=runtime.enabled,
            online=runtime.online,
            api_key_set=bool(runtime.api_key),
            last_seen_at=runtime.last_seen_at,
            version=status.version if status is not None else None,
            free_disk_bytes=status.free_disk_bytes if status is not None else None,
            current_job_id=current_job_id,
            protocol_ok=runtime.protocol_ok,
            last_error=runtime.last_error,
        )
