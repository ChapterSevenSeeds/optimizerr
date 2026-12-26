from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from pathlib import Path

from sqlalchemy import func, select, update

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import ACTIVE_JOB_STATES, IN_FLIGHT_JOB_STATES, Job, MediaFile
from optimizerr.server.filesystem import (
    library_root_available,
    now_epoch,
    safe_unlink,
    stat_file,
)
from optimizerr.server.job_runner import JobRunner
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import (
    AttemptInfo,
    AttemptRequeue,
    AttemptRuntime,
    FileStat,
    OutputConflict,
    RuntimeState,
    WorkerJobFailed,
    WorkerRuntime,
)
from optimizerr.server.worker_client import WorkerClient, WorkerClientError
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.media import (
    MediaProbeInfo,
    format_size,
    has_same_stem_video_sibling,
    output_candidates,
    pending_path_for,
    probe_media_file,
)
from optimizerr.shared.models import ProgressContract

log = logging.getLogger(f"optimizerr.{__name__}")

# A job that has not started executing can be updated in place when its file
# changes again (e.g. a file still being copied). Anything else gets a new job.
REUSABLE_JOB_STATES = ("pending", "queued", "blocked")

# Worker storage check mirrors the worker's own rule.
WORKER_DISK_MARGIN_BYTES = 64 * 1024 * 1024


def worker_needed_bytes(source_size_bytes: int) -> int:
    return source_size_bytes + max(WORKER_DISK_MARGIN_BYTES, source_size_bytes // 2)


class JobManager:
    """Single owner of every write to the `jobs` table.

    The loop wakes on `wake()` or at most once per second and runs a
    level-triggered pass:

    1. Reconcile files whose revision has not been handled yet.
    2. Release active jobs whose worker is gone.
    3. Requeue due retries, start probes and dispatch work.

    Execution (upload, transcode wait, download) happens in JobRunner, which
    reports outcomes back through the methods on this class.
    """

    def __init__(
        self,
        settings: ServerSettings,
        db: DatabaseManager,
        state: RuntimeState,
        worker_pool: WorkerPool,
        notifications: NotificationService,
        client: WorkerClient,
        limiter: TransferRateLimiter,
    ) -> None:
        self.settings = settings
        self.db = db
        self.state = state
        self.worker_pool = worker_pool
        self.notifications = notifications
        self.client = client
        self.limiter = limiter
        self.runner = JobRunner(self)
        self._wakeup = asyncio.Event()
        self._probing_jobs: set[int] = set()
        self._probe_tasks: set[asyncio.Task[None]] = set()
        self._runner_tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ loop

    def wake(self) -> None:
        self._wakeup.set()

    async def sleep(self) -> None:
        delay = await self._seconds_until_next_due()
        try:
            await asyncio.wait_for(self._wakeup.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass
        self._wakeup.clear()

    async def _seconds_until_next_due(self) -> float:
        now = now_epoch()
        async with self.db.session() as session:
            next_due = (
                await session.execute(
                    select(func.min(Job.run_after_epoch)).where(
                        Job.state.in_(("pending", "failed", "blocked")),
                        Job.run_after_epoch.is_not(None),
                    )
                )
            ).scalar_one_or_none()
        if next_due is None:
            return 1.0
        return max(0.0, min(1.0, next_due - now))

    async def loop(self) -> None:
        while not self.state.stopping:
            try:
                await self.run_pass()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Job manager pass failed")
            if self.state.stopping:
                return
            await self.sleep()

    async def run_pass(self) -> None:
        await self._reconcile_files()
        await self._release_lost_workers()
        await self._requeue_due()
        await self._start_probes()
        await self._dispatch_available()

    async def shutdown(self) -> None:
        tasks = list(self._probe_tasks) + list(self._runner_tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    # --------------------------------------------------------- file changes

    async def _reconcile_files(self) -> None:
        stop_attempts: list[tuple[str, int]] = []
        changed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                # Deleted files: cancel unfinished work, keep history.
                deleted_jobs = (
                    await session.execute(
                        select(Job)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(
                            MediaFile.deleted_at_epoch.is_not(None),
                            Job.state.in_(IN_FLIGHT_JOB_STATES),
                        )
                    )
                ).scalars().all()
                now = now_epoch()
                for job in deleted_jobs:
                    if job.attempt_id is not None and job.worker_id is not None:
                        stop_attempts.append((job.attempt_id, job.worker_id))
                    job.state = "cancelled"
                    job.error_string = "Source was deleted"
                    job.attempt_id = None
                    job.worker_id = None
                    job.run_after_epoch = None
                    job.updated_at_epoch = now
                    changed = True
                # Live files with a revision the manager has not handled yet.
                pending_files = (
                    await session.execute(
                        select(MediaFile)
                        .where(
                            MediaFile.deleted_at_epoch.is_(None),
                            MediaFile.revision > MediaFile.handled_revision,
                        )
                        .order_by(MediaFile.id)
                    )
                ).scalars().all()
                for media in pending_files:
                    stopped = await self._plan_file_change(session, media)
                    if stopped is not None:
                        stop_attempts.append(stopped)
                    media.handled_revision = media.revision
                    changed = True
                await session.commit()
        for attempt_id, worker_id in stop_attempts:
            await self._stop_attempt(attempt_id, worker_id, "Source changed or was deleted")
        if changed:
            self.wake()

    async def _plan_file_change(
        self, session, media: MediaFile
    ) -> tuple[str, int] | None:
        """Turn one new file revision into job state.

        Returns (attempt_id, worker_id) when an active attempt must be stopped.
        """
        latest = (
            await session.execute(
                select(Job).where(Job.file_id == media.id).order_by(Job.id.desc()).limit(1)
            )
        ).scalar_one_or_none()
        now = now_epoch()
        run_after = now + self.settings.settle_seconds
        stopped: tuple[str, int] | None = None

        if latest is not None and latest.state in REUSABLE_JOB_STATES:
            latest.file_revision = media.revision
            latest.source_size_bytes = media.size_bytes
            latest.source_mtime_ns = media.mtime_ns
            latest.state = "pending"
            latest.failure_count = 0
            latest.error_string = None
            latest.run_after_epoch = run_after
            latest.updated_at_epoch = now
            return None
        if latest is not None and latest.state in ACTIVE_JOB_STATES:
            if latest.attempt_id is not None and latest.worker_id is not None:
                stopped = (latest.attempt_id, latest.worker_id)
            latest.state = "cancelled"
            latest.error_string = "Source changed"
            latest.attempt_id = None
            latest.worker_id = None
            latest.run_after_epoch = None
            latest.updated_at_epoch = now

        output_path, existing_output = await self._choose_output(media)
        conflict = await self._conflict_for(session, media, output_path)
        job = Job(
            file_id=media.id,
            file_revision=media.revision,
            source_size_bytes=media.size_bytes,
            source_mtime_ns=media.mtime_ns,
            duration_seconds=0.0,
            is_hdr=False,
            output_path=str(output_path),
            owns_output=False,
            state="pending",
            failure_count=0,
            error_string=None,
            run_after_epoch=run_after,
            created_at_epoch=now,
            updated_at_epoch=now,
        )
        if existing_output is not None:
            # An already-optimized output exists: record it and never redo it.
            job.state = "skipped"
            job.owns_output = True
            job.output_path = str(existing_output)
            job.run_after_epoch = None
        elif conflict is not None:
            job.state = "blocked"
            job.error_string = conflict
            job.run_after_epoch = now + self.settings.scan_interval_seconds
            log.error(f"Skipping {media.source_path}: {conflict}: {output_path}")
        else:
            # A pending result without either output or a job is stale.
            safe_unlink(pending_path_for(output_path))
        session.add(job)
        return stopped

    def _library_for(self, media: MediaFile) -> Path:
        for library in self.settings.libraries:
            if library.name == media.library_name:
                return library
        return self.settings.libraries[0]

    async def _choose_output(self, media: MediaFile) -> tuple[Path, Path | None]:
        """Return the canonical output path and an existing newer optimized output."""
        library = self._library_for(media)
        source = Path(media.source_path)
        canonical, *legacy_names = output_candidates(
            self.settings.output_dir, library, source
        )
        sibling = await asyncio.to_thread(has_same_stem_video_sibling, source)

        def _inspect() -> Path | None:
            try:
                if canonical.is_file() and canonical.stat().st_mtime_ns > media.mtime_ns:
                    return canonical
            except OSError:
                pass
            if sibling:
                # Same-stem sources share the canonical name; never adopt the
                # extension-bearing legacy name on their behalf.
                return None
            for candidate in legacy_names:
                try:
                    if candidate.is_file() and candidate.stat().st_mtime_ns > media.mtime_ns:
                        return candidate
                except OSError:
                    continue
            return None

        return canonical, await asyncio.to_thread(_inspect)

    async def _conflict_for(
        self, session, media: MediaFile, output_path: Path
    ) -> str | None:
        """Return why a new job for this file cannot target `output_path`, if so."""
        # Only a concrete claim blocks a new job: another live file that has
        # already published/adopted this output, or has work in flight for it.
        # Two brand-new same-stem files both start; whichever publishes first
        # owns the path and the other becomes blocked at publish time.
        claimed = (
            await session.execute(
                select(Job.id)
                .join(MediaFile, Job.file_id == MediaFile.id)
                .where(
                    MediaFile.deleted_at_epoch.is_(None),
                    MediaFile.id != media.id,
                    Job.owns_output.is_(True),
                    Job.output_path == str(output_path),
                )
            )
        ).first()
        if claimed is not None:
            return "output path is already assigned to another source"
        if not output_path.is_file():
            return None
        owned = (
            await session.execute(
                select(Job.id).where(
                    Job.file_id == media.id,
                    Job.output_path == str(output_path),
                    Job.owns_output.is_(True),
                )
            )
        ).first()
        if owned is not None:
            return None
        return "good output path already exists"

    # ------------------------------------------------------- file reporting

    async def record_file_stat(self, file_id: int, stat: FileStat) -> bool:
        """Bump the revision when a live file's size or mtime changed."""
        changed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                media = await session.get(MediaFile, file_id)
                if (
                    media is None
                    or media.deleted_at_epoch is not None
                    or (media.size_bytes == stat.size and media.mtime_ns == stat.mtime_ns)
                ):
                    return False
                media.size_bytes = stat.size
                media.mtime_ns = stat.mtime_ns
                media.revision += 1
                await session.commit()
                changed = True
        if changed:
            self.wake()
        return changed

    async def record_file_deleted(self, file_id: int) -> bool:
        """Mark a source deleted, unless its library root itself is unavailable.

        Both the scanner and the fast watcher go through here, so an unmounted
        share can never be mistaken for "every file was deleted".
        """
        async with self.db.session() as session:
            media = await session.get(MediaFile, file_id)
            if media is None or media.deleted_at_epoch is not None:
                return False
            library = self._library_for(media)
        if not await asyncio.to_thread(library_root_available, library):
            log.error(
                f"Library {library} is missing, unreadable or empty; not treating {file_id} as deleted"
            )
            return False
        async with self.state.state_lock:
            async with self.db.session() as session:
                result = await session.execute(
                    update(MediaFile)
                    .where(MediaFile.id == file_id, MediaFile.deleted_at_epoch.is_(None))
                    .values(deleted_at_epoch=now_epoch())
                )
                await session.commit()
                changed = bool(getattr(result, "rowcount", 0))
        if changed:
            self.wake()
        return changed

    async def check_file(self, file_id: int) -> str:
        """Re-stat a source for the scanner/runner.

        Returns "unchanged", "changed" (revision bumped), "missing" (marked
        deleted) or "error" (could not stat; callers should not treat as a
        source change).
        """
        async with self.db.session() as session:
            media = await session.get(MediaFile, file_id)
            if media is None or media.deleted_at_epoch is not None:
                return "missing"
            source_path = Path(media.source_path)
            size, mtime_ns = media.size_bytes, media.mtime_ns
        try:
            stat = await asyncio.to_thread(stat_file, source_path)
        except OSError:
            return "error"
        if stat is None:
            await self.record_file_deleted(file_id)
            return "missing"
        if stat.size == size and stat.mtime_ns == mtime_ns:
            return "unchanged"
        await self.record_file_stat(file_id, stat)
        return "changed"

    # ------------------------------------------------------------- recovery

    async def recover(self) -> None:
        """Reconcile active jobs after a server restart."""
        async with self.state.state_lock:
            async with self.db.session() as session:
                active = (
                    await session.execute(
                        select(Job, MediaFile)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(Job.state.in_(ACTIVE_JOB_STATES))
                    )
                ).all()
                now = now_epoch()
                for job, media in active:
                    if media.deleted_at_epoch is not None:
                        job.state = "cancelled"
                        job.error_string = "Source was deleted"
                        job.attempt_id = None
                        job.worker_id = None
                        job.run_after_epoch = None
                        job.updated_at_epoch = now
                        continue
                    if (
                        job.attempt_id is None
                        or job.worker_id is None
                        or job.worker_id not in self.state.workers
                        or job.file_revision != media.revision
                    ):
                        job.state = "pending"
                        job.error_string = None
                        job.attempt_id = None
                        job.worker_id = None
                        job.run_after_epoch = now
                        job.updated_at_epoch = now
                        continue
                    self.state.active_attempts[job.attempt_id] = AttemptRuntime(
                        attempt_id=job.attempt_id,
                        job_id=job.id,
                        worker_id=job.worker_id,
                    )
                    self.state.progress[job.id] = None
                await session.commit()
        for attempt_id in list(self.state.active_attempts):
            self._spawn_runner(attempt_id)
        if self.state.active_attempts:
            log.info(f"Recovered {len(self.state.active_attempts)} active job(s) after restart")
        self.wake()

    # --------------------------------------------------------------- probes

    async def _start_probes(self) -> None:
        current = now_epoch()
        async with self.db.session() as session:
            candidates = (
                await session.execute(
                    select(Job.id).where(
                        Job.state == "pending",
                        Job.run_after_epoch.is_not(None),
                        Job.run_after_epoch <= current,
                        Job.id.notin_(self._probing_jobs),
                    )
                )
            ).scalars().all()
        for job_id in candidates:
            self._probing_jobs.add(job_id)
            task = asyncio.create_task(self._probe_job(job_id), name=f"probe-{job_id}")
            self._probe_tasks.add(task)
            task.add_done_callback(self._probe_tasks.discard)

    async def _probe_job(self, job_id: int) -> None:
        failed_notification: str | None = None
        try:
            async with self.db.session() as session:
                row = (
                    await session.execute(
                        select(Job, MediaFile)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(Job.id == job_id)
                    )
                ).first()
                if row is None:
                    return
                job, media = row
                file_revision = job.file_revision
                source_path = Path(media.source_path)
                size_bytes, mtime_ns = media.size_bytes, media.mtime_ns
            library = self._library_for(media) if media is not None else None
            try:
                probe: MediaProbeInfo | None = await asyncio.to_thread(
                    probe_media_file, source_path
                )
                probe_exc: Exception | None = None
            except Exception as exc:
                probe = None
                probe_exc = exc
            if probe is None and library is not None and not await asyncio.to_thread(
                library_root_available, library
            ):
                # The library itself is unavailable (e.g. unmounted share): this
                # says nothing about the file, so stay pending without penalty.
                log.error(
                    f"Library {library} is unavailable; postponing probe of {source_path}"
                )
                async with self.state.state_lock:
                    async with self.db.session() as session:
                        job = await session.get(Job, job_id)
                        if job is not None and job.state == "pending":
                            job.run_after_epoch = now_epoch() + self.settings.source_watch_interval_seconds
                            job.updated_at_epoch = now_epoch()
                            await session.commit()
                self.wake()
                return

            finished = False
            async with self.state.state_lock:
                async with self.db.session() as session:
                    job = await session.get(Job, job_id)
                    media = await session.get(MediaFile, job.file_id) if job is not None else None
                    if (
                        job is None
                        or media is None
                        or job.state != "pending"
                        or media.deleted_at_epoch is not None
                        or media.revision != file_revision
                        or media.size_bytes != size_bytes
                        or media.mtime_ns != mtime_ns
                    ):
                        return
                    now = now_epoch()
                    if probe is None:
                        job.failure_count += 1
                        job.state = "failed"
                        job.error_string = f"Failed to probe media: {probe_exc}"
                        log.warning(f"Failed to probe {source_path}: {probe_exc}")
                        if job.failure_count < self.settings.max_processing_tries:
                            job.run_after_epoch = now + self.settings.scan_interval_seconds
                        else:
                            job.run_after_epoch = None
                            failed_notification = (
                                f"Failed to optimize {source_path}: {job.error_string}"
                            )
                    elif not probe.is_4k_or_higher:
                        log.info(f"Skipping non-4K file: {source_path}")
                        job.state = "skipped"
                        job.error_string = None
                        job.run_after_epoch = None
                    else:
                        job.duration_seconds = probe.duration_seconds
                        job.is_hdr = probe.is_hdr
                        job.failure_count = 0
                        job.error_string = None
                        job.state = "queued"
                        job.run_after_epoch = None
                    job.updated_at_epoch = now
                    await session.commit()
                    finished = True
            if finished:
                if failed_notification is not None:
                    self.notifications.notify("Optimization failed", failed_notification)
                self.wake()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception(f"Unexpected error probing job {job_id}")
        finally:
            self._probing_jobs.discard(job_id)

    # ------------------------------------------------------------- dispatch

    def available_workers(self) -> list[WorkerRuntime]:
        busy = {ar.worker_id for ar in self.state.active_attempts.values()}
        now = time.monotonic()
        available: list[WorkerRuntime] = []
        for runtime in self.state.workers.values():
            if not runtime.enabled or not runtime.online or not runtime.protocol_ok:
                continue
            if runtime.id in busy or runtime.cooldown_until > now:
                continue
            if runtime.status is None:
                continue
            status_job = runtime.status.job
            if status_job is not None and status_job.attempt_id in self.state.active_attempts:
                continue
            available.append(runtime)
        return available

    def _fits(self, runtime: WorkerRuntime, source_size_bytes: int) -> bool:
        if runtime.status is None:
            return False
        return runtime.status.free_disk_bytes >= worker_needed_bytes(source_size_bytes)

    async def _dispatch_available(self) -> None:
        while not self.state.stopping:
            available = self.available_workers()
            if not available:
                return
            dispatched = False
            async with self.state.state_lock:
                async with self.db.session() as session:
                    candidates = (
                        await session.execute(
                            select(Job)
                            .where(Job.state == "queued", Job.attempt_id.is_(None))
                            .order_by(Job.id)
                        )
                    ).scalars().all()
                    chosen_job: Job | None = None
                    chosen_worker: WorkerRuntime | None = None
                    for job in candidates:
                        worker = next(
                            (w for w in available if self._fits(w, job.source_size_bytes)),
                            None,
                        )
                        if worker is not None:
                            chosen_job, chosen_worker = job, worker
                            break
                        if job.error_string is None:
                            # Explain why it is waiting; do not count a failure.
                            job.error_string = "No available worker has enough free disk space"
                            await session.commit()
                    if chosen_job is None or chosen_worker is None:
                        return
                    attempt_id = uuid.uuid4().hex
                    now = now_epoch()
                    chosen_job.state = "uploading"
                    chosen_job.attempt_id = attempt_id
                    chosen_job.worker_id = chosen_worker.id
                    chosen_job.error_string = None
                    chosen_job.run_after_epoch = None
                    chosen_job.updated_at_epoch = now
                    media = await session.get(MediaFile, chosen_job.file_id)
                    await session.commit()
                    assert media is not None
                    self.state.active_attempts[attempt_id] = AttemptRuntime(
                        attempt_id=attempt_id,
                        job_id=chosen_job.id,
                        worker_id=chosen_worker.id,
                    )
                    self.state.progress[chosen_job.id] = None
                    self._spawn_runner(attempt_id)
                    dispatched = True
                    log.info(
                        f"Dispatching {media.source_path} ({format_size(chosen_job.source_size_bytes)}) "
                        f"to worker {chosen_worker.name} as attempt {attempt_id}"
                    )
                    self.notifications.notify(
                        "Optimization started",
                        f"Started optimizing {media.source_path} "
                        f"({format_size(chosen_job.source_size_bytes)}) to {chosen_job.output_path} "
                        f"using worker {chosen_worker.name}.",
                    )
            if dispatched:
                self.wake()
            else:
                return

    # ----------------------------------------------------------- worker loss

    async def _release_lost_workers(self) -> None:
        for attempt in list(self.state.active_attempts.values()):
            worker = self.state.workers.get(attempt.worker_id)
            if worker is None:
                await self.release(attempt.attempt_id, "Worker no longer exists")
        for runtime in list(self.state.workers.values()):
            if runtime.online or not self.worker_dead(runtime):
                continue
            for attempt in list(self.state.active_attempts.values()):
                if attempt.worker_id == runtime.id:
                    await self.release(
                        attempt.attempt_id, f"Worker {runtime.name} became unreachable"
                    )

    def worker_dead(self, runtime: WorkerRuntime) -> bool:
        now = time.monotonic()
        reference = runtime.last_ok if runtime.last_ok is not None else runtime.created_mono
        offline_since = reference + self.settings.worker_offline_threshold_seconds
        return now - offline_since > self.settings.worker_offline_grace_seconds

    async def worker_removed(self, worker_id: int) -> None:
        for attempt in list(self.state.active_attempts.values()):
            if attempt.worker_id == worker_id:
                await self.release(attempt.attempt_id, "Worker was removed")

    # ------------------------------------------------------------ runner API

    def _spawn_runner(self, attempt_id: str) -> None:
        runtime = self.state.active_attempts.get(attempt_id)
        if runtime is None:
            return

        async def _guarded() -> None:
            info: AttemptInfo | None = None
            try:
                info = await self.load_attempt_info(attempt_id)
                if info is None:
                    return
                await self.runner.run(info)
            except asyncio.CancelledError:
                raise
            except WorkerJobFailed as exc:
                if info is not None:
                    await self.fail(info, str(exc))
            except WorkerClientError as exc:
                if info is not None:
                    await self.fail(info, str(exc))
            except Exception as exc:
                if info is not None:
                    log.exception(f"Unexpected error driving attempt {attempt_id}")
                    await self.fail(info, str(exc))
                else:
                    log.exception(f"Unexpected error preparing attempt {attempt_id}")
            finally:
                if info is not None:
                    self._forget_attempt(attempt_id, info.job_id)

        task = asyncio.create_task(_guarded(), name=f"attempt-{attempt_id}")
        runtime.task = task
        self._runner_tasks.add(task)
        task.add_done_callback(self._runner_tasks.discard)

    def _forget_attempt(self, attempt_id: str, job_id: int) -> None:
        self.state.active_attempts.pop(attempt_id, None)
        if not any(ar.job_id == job_id for ar in self.state.active_attempts.values()):
            self.state.progress.pop(job_id, None)

    async def _stop_attempt(
        self, attempt_id: str, worker_id: int, reason: str
    ) -> None:
        runtime = self.state.active_attempts.pop(attempt_id, None)
        task = runtime.task if runtime is not None else None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if not self.state.stopping:
            await self.worker_pool.delete_job(worker_id, attempt_id)
        log.warning(f"Stopped attempt {attempt_id} on worker {worker_id}: {reason}")

    async def load_attempt_info(self, attempt_id: str) -> AttemptInfo | None:
        async with self.db.session() as session:
            row = (
                await session.execute(
                    select(Job, MediaFile)
                    .join(MediaFile, Job.file_id == MediaFile.id)
                    .where(Job.attempt_id == attempt_id)
                )
            ).first()
            if row is None:
                return None
            job, media = row
            if job.state not in ACTIVE_JOB_STATES or job.worker_id is None:
                return None
            return AttemptInfo(
                attempt_id=attempt_id,
                job_id=job.id,
                file_id=media.id,
                worker_id=job.worker_id,
                source_path=Path(media.source_path),
                output_path=Path(job.output_path),
                source_size_bytes=job.source_size_bytes,
                source_mtime_ns=job.source_mtime_ns,
                duration_seconds=job.duration_seconds,
                is_hdr=job.is_hdr,
                source_name=Path(media.source_path).name,
            )

    async def set_stage(self, info: AttemptInfo, stage: str) -> bool:
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = await session.get(Job, info.job_id)
                if (
                    job is None
                    or job.attempt_id != info.attempt_id
                    or job.state not in ACTIVE_JOB_STATES
                ):
                    return False
                if job.state != stage:
                    job.state = stage
                    job.updated_at_epoch = now_epoch()
                    await session.commit()
        return True

    def set_progress(self, info: AttemptInfo, progress: ProgressContract | None) -> None:
        runtime = self.state.active_attempts.get(info.attempt_id)
        if runtime is None:
            return
        self.state.progress[info.job_id] = progress

    async def release(
        self,
        attempt_id: str,
        reason: str,
        *,
        avoid_worker_id: int | None = None,
        delay_seconds: float = 0.0,
    ) -> None:
        """Requeue an attempt without counting a failure."""
        job_id: int | None = None
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = (
                    await session.execute(select(Job).where(Job.attempt_id == attempt_id))
                ).scalar_one_or_none()
                if job is None:
                    return
                job_id = job.id
                now = now_epoch()
                job.state = "pending"
                job.attempt_id = None
                job.worker_id = None
                job.error_string = None
                job.run_after_epoch = now + delay_seconds
                job.updated_at_epoch = now
                safe_unlink(pending_path_for(Path(job.output_path)))
                await session.commit()
        await self._cleanup_attempt(attempt_id, job_id, avoid_worker_id)
        log.warning(f"Requeued job {job_id}: {reason}")
        self.wake()

    async def _cleanup_attempt(
        self, attempt_id: str, job_id: int, avoid_worker_id: int | None
    ) -> None:
        runtime = self.state.active_attempts.pop(attempt_id, None)
        worker_id = runtime.worker_id if runtime is not None else None
        if (
            runtime is not None
            and runtime.task is not None
            and runtime.task is not asyncio.current_task()
        ):
            runtime.task.cancel()
        if worker_id is not None and not self.state.stopping:
            await self.worker_pool.delete_job(worker_id, attempt_id)
        if avoid_worker_id is not None:
            worker = self.state.workers.get(avoid_worker_id)
            if worker is not None:
                worker.cooldown_until = time.monotonic() + 5.0
        if not any(ar.job_id == job_id for ar in self.state.active_attempts.values()):
            self.state.progress.pop(job_id, None)

    async def fail(self, info: AttemptInfo, error_string: str) -> None:
        """Count a real failure against the job's retry budget."""
        failed_for_good = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = await session.get(Job, info.job_id)
                if (
                    job is None
                    or job.attempt_id != info.attempt_id
                    or job.state not in ACTIVE_JOB_STATES
                ):
                    return
                now = now_epoch()
                job.failure_count += 1
                job.state = "failed"
                job.error_string = error_string
                job.attempt_id = None
                job.worker_id = info.worker_id
                job.updated_at_epoch = now
                if job.failure_count < self.settings.max_processing_tries:
                    job.run_after_epoch = now + self.settings.scan_interval_seconds
                else:
                    job.run_after_epoch = None
                    failed_for_good = True
                safe_unlink(pending_path_for(Path(job.output_path)))
                await session.commit()
            self.state.progress.pop(info.job_id, None)
        runtime = self.state.active_attempts.pop(info.attempt_id, None)
        if (
            runtime is not None
            and runtime.task is not None
            and runtime.task is not asyncio.current_task()
        ):
            runtime.task.cancel()
        if not self.state.stopping:
            await self.worker_pool.delete_job(info.worker_id, info.attempt_id)
        if failed_for_good:
            log.error(f"Optimization failed for {info.source_path}: {error_string}")
            self.notifications.notify(
                "Optimization failed",
                f"Failed to optimize {info.source_path}: {error_string}",
            )
        else:
            log.warning(f"Optimization attempt failed for {info.source_path}: {error_string}")
        self.wake()

    async def complete(
        self, info: AttemptInfo, result_size: int, pending_path: Path
    ) -> None:
        """Validate the source, publish the downloaded result and finish the job.

        Publishing errors that are not the job's fault (another file appeared at
        the output path) block the job instead of consuming the retry budget.
        """
        published = False
        conflict: str | None = None
        source_changed = False
        missing = False
        stat_error = False
        output_path = ""
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = await session.get(Job, info.job_id)
                media = await session.get(MediaFile, info.file_id)
                if (
                    job is None
                    or media is None
                    or job.attempt_id != info.attempt_id
                    or job.state not in ACTIVE_JOB_STATES
                ):
                    return
                now = now_epoch()
                try:
                    stat = await asyncio.to_thread(stat_file, info.source_path)
                except OSError:
                    # Transient stat error: leave the source and job alone and
                    # retry shortly without counting a failure.
                    stat = None
                    stat_error = True
                if stat_error:
                    job.state = "pending"
                    job.attempt_id = None
                    job.error_string = None
                    job.run_after_epoch = now + 1.0
                    job.updated_at_epoch = now
                elif stat is None:
                    media.deleted_at_epoch = now
                    missing = True
                elif stat.size != info.source_size_bytes or stat.mtime_ns != info.source_mtime_ns:
                    media.size_bytes = stat.size
                    media.mtime_ns = stat.mtime_ns
                    media.revision += 1
                    source_changed = True
                else:
                    try:
                        if not pending_path.is_file() or pending_path.stat().st_size != result_size:
                            raise WorkerJobFailed(
                                f"Incomplete result copy: expected {result_size} bytes"
                            )
                        await self._publish_file(session, job, media, pending_path)
                    except OutputConflict as exc:
                        conflict = str(exc)
                    except WorkerJobFailed as exc:
                        await self._fail_in_session(session, job, info, str(exc))
                    else:
                        job.state = "finished"
                        job.owns_output = True
                        job.error_string = None
                        job.run_after_epoch = None
                        job.attempt_id = None
                        job.worker_id = info.worker_id
                        job.updated_at_epoch = now
                        published = True
                if stat_error:
                    pass
                elif missing:
                    job.state = "cancelled"
                    job.error_string = "Source was deleted"
                    job.attempt_id = None
                    job.run_after_epoch = None
                    job.updated_at_epoch = now
                elif source_changed:
                    job.state = "cancelled"
                    job.error_string = "Source changed"
                    job.attempt_id = None
                    job.run_after_epoch = None
                    job.updated_at_epoch = now
                elif conflict is not None:
                    job.state = "blocked"
                    job.error_string = conflict
                    job.attempt_id = None
                    job.run_after_epoch = now + self.settings.scan_interval_seconds
                    job.updated_at_epoch = now
                    log.error(f"Skipping {info.source_path}: {conflict}: {job.output_path}")
                await session.commit()
                if published:
                    output_path = job.output_path
        if not published:
            safe_unlink(pending_path)
        await self._cleanup_attempt(info.attempt_id, info.job_id, None)
        if published:
            log.info(f"Finished optimizing {info.source_path} -> {output_path}")
            self.notifications.notify(
                "Optimization finished",
                f"Finished optimizing {info.source_path} to {output_path}",
            )
        self.wake()

    async def _fail_in_session(
        self, session, job: Job, info: AttemptInfo, error_string: str
    ) -> None:
        now = now_epoch()
        job.failure_count += 1
        job.state = "failed"
        job.error_string = error_string
        job.attempt_id = None
        job.worker_id = info.worker_id
        job.updated_at_epoch = now
        if job.failure_count < self.settings.max_processing_tries:
            job.run_after_epoch = now + self.settings.scan_interval_seconds
        else:
            job.run_after_epoch = None
            log.error(f"Optimization failed for {info.source_path}: {error_string}")
            self.notifications.notify(
                "Optimization failed",
                f"Failed to optimize {info.source_path}: {error_string}",
            )
        self.state.progress.pop(info.job_id, None)

    async def _publish_file(
        self, session, job: Job, media: MediaFile, pending_path: Path
    ) -> None:
        target = Path(job.output_path)
        other = (
            await session.execute(
                select(Job.id)
                .join(MediaFile, Job.file_id == MediaFile.id)
                .where(
                    MediaFile.deleted_at_epoch.is_(None),
                    Job.owns_output.is_(True),
                    Job.output_path == str(target),
                    Job.file_id != job.file_id,
                )
            )
        ).first()
        if other is not None:
            raise OutputConflict("output path is already assigned to another source")
        if target.is_file():
            owned_here = (
                await session.execute(
                    select(Job.id).where(
                        Job.file_id == job.file_id,
                        Job.output_path == str(target),
                        Job.owns_output.is_(True),
                    )
                )
            ).first()
            if owned_here is None:
                raise OutputConflict("good output path already exists")
        target.parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(pending_path.replace, target)
        job.owns_output = True
        # Remove an older v1-style output name now that the clean one exists.
        library = self._library_for(media)
        for legacy in output_candidates(
            self.settings.output_dir, library, Path(media.source_path)
        )[1:]:
            legacy_owned = (
                await session.execute(
                    select(Job.id).where(
                        Job.file_id == job.file_id,
                        Job.output_path == str(legacy),
                        Job.owns_output.is_(True),
                    )
                )
            ).first()
            if legacy_owned is not None:
                safe_unlink(legacy)

    # ------------------------------------------------------------ due work

    async def _requeue_due(self) -> None:
        now = now_epoch()
        changed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                due = (
                    await session.execute(
                        select(Job, MediaFile)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(
                            MediaFile.deleted_at_epoch.is_(None),
                            Job.state.in_(("failed", "blocked")),
                            Job.run_after_epoch.is_not(None),
                            Job.run_after_epoch <= now,
                        )
                    )
                ).all()
                for job, media in due:
                    if job.state == "blocked":
                        # Stay blocked while the conflict persists; do not waste
                        # a probe and a transcode on an unusable output path.
                        conflict = await self._conflict_for(
                            session, media, Path(job.output_path)
                        )
                        if conflict is not None:
                            job.error_string = conflict
                            job.run_after_epoch = now + self.settings.scan_interval_seconds
                            job.updated_at_epoch = now
                            changed = True
                            continue
                    # Probe again on retry: the file may have been replaced or
                    # fixed, and an ffprobe is cheap compared to a transcode.
                    job.state = "pending"
                    job.run_after_epoch = now
                    job.error_string = None
                    job.updated_at_epoch = now
                    changed = True
                if changed:
                    await session.commit()

    async def retry_job(self, job_id: int) -> bool:
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = await session.get(Job, job_id)
                if job is None or job.state != "failed":
                    return False
                job.state = "pending"
                job.failure_count = 0
                job.error_string = None
                job.run_after_epoch = now_epoch()
                job.updated_at_epoch = now_epoch()
                await session.commit()
        self.wake()
        return True
