from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import stat as stat_module
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sqlalchemy import and_, delete, func, or_, select, update

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import (
    ACTIVE_JOB_STATES,
    IN_FLIGHT_JOB_STATES,
    AppSettings,
    Job,
    Library,
    MediaFile,
)
from optimizerr.server.filesystem import (
    await_blocking,
    inspect_output_path,
    is_publish_placeholder,
    library_root_available,
    now_epoch,
    output_root_available,
    path_is_missing,
    path_is_within,
    publish_no_overwrite,
    safe_unlink,
    stat_file,
)
from optimizerr.server.storage import LibraryInfo, StorageConfig
from optimizerr.server.job_runner import JobRunner
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.state import (
    AttemptInfo,
    AttemptRequeue,
    AttemptRuntime,
    CompleteResult,
    DONE,
    FileStat,
    OutputConflict,
    RuntimeState,
    WAIT,
    WorkerJobFailed,
    WorkerRuntime,
)
from optimizerr.server.worker_client import WorkerClient, WorkerClientError
from optimizerr.server.worker_pool import WorkerPool
from optimizerr.shared.media import (
    MediaProbeInfo,
    canonical_output_path,
    format_size,
    pending_attempt_id,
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

# ffprobe calls run on their own small pool so a large scan cannot flood the
# default executor used by source reads, result writes and source checks.
MAX_CONCURRENT_PROBES = 3


def worker_needed_bytes(source_size_bytes: int) -> int:
    return source_size_bytes + max(WORKER_DISK_MARGIN_BYTES, source_size_bytes // 2)


# (attempt_id, worker_id, job_id, output_path) for an active attempt to stop.
StopAttempt = tuple[str, int, int, str]


OUTPUT_UNAVAILABLE_REASON = "Output directory is unavailable"


def inspect_publish_intent(target: Path, pending: Path, size: int) -> str:
    """Inspect an interrupted publish without moving any file.

    Returns "published", "not_published" or "unknown" (storage unavailable).
    Only a target of the expected size, or a pending file that is the same file
    as the target, proves the result was published.
    """
    try:
        pending_stat = pending.stat()
    except FileNotFoundError:
        pending_stat = None
    except OSError:
        return "unknown"
    try:
        target_stat = target.stat()
    except FileNotFoundError:
        target_stat = None
    except OSError:
        return "unknown"
    if pending_stat is None:
        if (
            target_stat is not None
            and stat_module.S_ISREG(target_stat.st_mode)
            and target_stat.st_size == size
            and not is_publish_placeholder(target)
        ):
            return "published"
        return "not_published"
    if target_stat is not None:
        try:
            same = os.path.samefile(pending, target)
        except FileNotFoundError:
            same = False
        except OSError:
            return "unknown"
        if same:
            try:
                pending.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                return "unknown"
            return "published"
    return "not_published"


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
        storage: StorageConfig,
        worker_pool: WorkerPool,
        notifications: NotificationService,
        client: WorkerClient,
        limiter: TransferRateLimiter,
    ) -> None:
        self.settings = settings
        self.db = db
        self.state = state
        self.storage = storage
        self.worker_pool = worker_pool
        self.notifications = notifications
        self.client = client
        self.limiter = limiter
        self.runner = JobRunner(self)
        self._wakeup = asyncio.Event()
        self._probing_jobs: set[int] = set()
        self._probe_tasks: set[asyncio.Task[None]] = set()
        self._runner_tasks: set[asyncio.Task[None]] = set()
        self._cleanup_tasks: set[asyncio.Task[None]] = set()
        self._publishing: set[int] = set()
        self._probe_executor = ThreadPoolExecutor(
            max_workers=MAX_CONCURRENT_PROBES, thread_name_prefix="optimizerr-probe"
        )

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

    def _probe_slots_free(self) -> int:
        return MAX_CONCURRENT_PROBES - len(self._probing_jobs)

    async def _seconds_until_next_due(self) -> float:
        """Earliest deadline the next pass can act on.

        Only live files with a current job count: an overdue deadline on an
        obsolete or deleted job would otherwise make the manager loop spin
        without waiting.
        """
        now = now_epoch()
        next_due: list[float] = []
        async with self.db.session() as session:
            retry_due = (
                await session.execute(
                    select(func.min(Job.run_after_epoch))
                    .join(MediaFile, Job.file_id == MediaFile.id)
                    .where(
                        MediaFile.deleted_at_epoch.is_(None),
                        Job.file_revision == MediaFile.revision,
                        Job.state.in_(("failed", "blocked")),
                        Job.run_after_epoch.is_not(None),
                    )
                )
            ).scalar_one_or_none()
            if retry_due is not None:
                next_due.append(retry_due)
            if self._probe_slots_free() > 0:
                probe_filters = [
                    MediaFile.deleted_at_epoch.is_(None),
                    Job.file_revision == MediaFile.revision,
                    Job.state == "pending",
                    Job.run_after_epoch.is_not(None),
                ]
                if self._probing_jobs:
                    probe_filters.append(Job.id.notin_(self._probing_jobs))
                probe_due = (
                    await session.execute(
                        select(func.min(Job.run_after_epoch))
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(*probe_filters)
                    )
                ).scalar_one_or_none()
                if probe_due is not None:
                    next_due.append(probe_due)
        if not next_due:
            return 1.0
        return max(0.0, min(1.0, min(next_due) - now))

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
        await self._resolve_publish_intents()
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
        for task in list(self._cleanup_tasks):
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        self._probe_executor.shutdown(wait=False, cancel_futures=True)

    # --------------------------------------------------------- file changes

    async def _reconcile_files(self) -> None:
        stop_attempts: list[StopAttempt] = []
        changed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                # Deleted files: cancel unfinished and blocked work, keep history.
                deleted_jobs = (
                    await session.execute(
                        select(Job)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(
                            MediaFile.deleted_at_epoch.is_not(None),
                            Job.state.in_((*IN_FLIGHT_JOB_STATES, "blocked")),
                            Job.publish_size_bytes.is_(None),
                        )
                    )
                ).scalars().all()
                now = now_epoch()
                for job in deleted_jobs:
                    if (
                        job.state in ACTIVE_JOB_STATES
                        and job.attempt_id is not None
                        and job.worker_id is not None
                    ):
                        stop_attempts.append(
                            (job.attempt_id, job.worker_id, job.id, job.output_path)
                        )
                    job.state = "cancelled"
                    job.error_string = "Source was deleted"
                    job.attempt_id = None
                    job.worker_id = None
                    job.run_after_epoch = None
                    job.updated_at_epoch = now
                    changed = True
                # Failed jobs of a deleted source must stop retrying, but keep
                # their failure count and error as history.
                stale_failed = (
                    await session.execute(
                        select(Job)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(
                            MediaFile.deleted_at_epoch.is_not(None),
                            Job.state == "failed",
                            Job.run_after_epoch.is_not(None),
                        )
                    )
                ).scalars().all()
                for job in stale_failed:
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
                    stopped, planned = await self._plan_file_change(session, media)
                    if stopped is not None:
                        stop_attempts.append(stopped)
                    if planned:
                        media.handled_revision = media.revision
                        changed = True
                await session.commit()
        for attempt_id, worker_id, job_id, output_path in stop_attempts:
            await self._stop_attempt(
                attempt_id,
                worker_id,
                "Source changed or was deleted",
                job_id=job_id,
                output_path=Path(output_path),
            )
        if changed:
            self.wake()

    async def _plan_file_change(
        self, session, media: MediaFile
    ) -> tuple[StopAttempt | None, bool]:
        """Turn one new file revision into job state.

        Returns (stopped attempt or None, whether the revision was handled).
        A revision is left unhandled while no output directory is configured so
        it is planned as soon as one is saved.
        """
        library = self._library_for(media)
        output_dir = self.storage.output_dir
        if library is None or output_dir is None:
            return None, False
        latest = (
            await session.execute(
                select(Job).where(Job.file_id == media.id).order_by(Job.id.desc()).limit(1)
            )
        ).scalar_one_or_none()
        if latest is not None and latest.publish_size_bytes is not None:
            # An unresolved publication must be resolved before the job can be
            # cancelled, released or re-planned.
            return None, False
        now = now_epoch()
        run_after = now + self.settings.settle_seconds
        stopped: StopAttempt | None = None

        if latest is not None and latest.state in REUSABLE_JOB_STATES:
            output_path, existing_output, conflict = await self._plan_output(
                session, media, library, output_dir
            )
            latest.file_revision = media.revision
            latest.source_size_bytes = media.size_bytes
            latest.source_mtime_ns = media.mtime_ns
            latest.output_path = str(existing_output or output_path)
            latest.owns_output = existing_output is not None
            latest.failure_count = 0
            if existing_output is not None:
                # An already-optimized output exists: record it and never redo it.
                latest.state = "skipped"
                latest.error_string = None
                latest.run_after_epoch = None
            elif conflict is not None:
                latest.state = "blocked"
                latest.error_string = conflict
                latest.run_after_epoch = now + self.settings.scan_interval_seconds
                log.error(f"Skipping {media.source_path}: {conflict}: {output_path}")
            else:
                latest.state = "pending"
                latest.error_string = None
                latest.run_after_epoch = run_after
            latest.updated_at_epoch = now
            return None, True
        if latest is not None:
            if latest.state in ACTIVE_JOB_STATES:
                if latest.attempt_id is not None and latest.worker_id is not None:
                    stopped = (
                        latest.attempt_id,
                        latest.worker_id,
                        latest.id,
                        latest.output_path,
                    )
                latest.state = "cancelled"
                latest.error_string = "Source changed"
                latest.attempt_id = None
                latest.worker_id = None
                latest.run_after_epoch = None
                latest.updated_at_epoch = now
            elif latest.run_after_epoch is not None:
                # Keep the failure/blocked history, but an obsolete job must not
                # keep waking the manager with a retry deadline.
                latest.run_after_epoch = None
                latest.updated_at_epoch = now
        older_scheduled = (
            await session.execute(
                select(Job).where(
                    Job.file_id == media.id,
                    Job.run_after_epoch.is_not(None),
                    Job.id != (latest.id if latest is not None else -1),
                )
            )
        ).scalars().all()
        for old in older_scheduled:
            old.run_after_epoch = None
            old.updated_at_epoch = now

        output_path, existing_output, conflict = await self._plan_output(
            session, media, library, output_dir
        )
        job = Job(
            file_id=media.id,
            file_revision=media.revision,
            source_size_bytes=media.size_bytes,
            source_mtime_ns=media.mtime_ns,
            duration_seconds=0.0,
            is_hdr=False,
            output_path=str(existing_output or output_path),
            owns_output=existing_output is not None,
            state="pending",
            failure_count=0,
            error_string=None,
            run_after_epoch=run_after,
            created_at_epoch=now,
            updated_at_epoch=now,
        )
        if existing_output is not None:
            job.state = "skipped"
            job.run_after_epoch = None
        elif conflict is not None:
            job.state = "blocked"
            job.error_string = conflict
            job.run_after_epoch = now + self.settings.scan_interval_seconds
            log.error(f"Skipping {media.source_path}: {conflict}: {output_path}")
        session.add(job)
        return stopped, True

    def _library_for(self, media: MediaFile) -> LibraryInfo | None:
        return self.storage.library(media.library_id)

    async def _plan_output(
        self, session, media: MediaFile, library: LibraryInfo, output_dir: Path
    ) -> tuple[Path, Path | None, str | None]:
        """Return (canonical path, adoptable existing output, blocking conflict).

        Order matters: another live source's claim blocks first, then an
        adoptable output is taken, then an unowned file at the path blocks.
        """
        output_path, existing_output = await self._choose_output(
            session, media, library, output_dir
        )
        if await self._claimed_by_other(session, media, output_path):
            return output_path, None, "output path is already assigned to another source"
        if existing_output is not None:
            return output_path, existing_output, None
        if await self._untracked_output_exists(session, media, output_path):
            return output_path, None, "good output path already exists"
        return output_path, None, None

    async def _choose_output(
        self, session, media: MediaFile, library: LibraryInfo, output_dir: Path
    ) -> tuple[Path, Path | None]:
        """Return the canonical output path and an existing optimized output."""
        source = Path(media.source_path)
        canonical = await asyncio.to_thread(
            canonical_output_path, output_dir, library.name, library.path, source
        )

        def _inspect() -> Path | None:
            try:
                if (
                    inspect_output_path(canonical) == "file"
                    and canonical.stat().st_mtime_ns > media.mtime_ns
                ):
                    return canonical
            except OSError:
                pass
            return None

        existing = await asyncio.to_thread(_inspect)
        if existing is None:
            return canonical, None
        # An output owned by an older revision of this source is only adopted
        # when that revision had the same size and modified time: a source that
        # vanished and came back unchanged keeps its output, while a replacement
        # that happened to keep its mtime is processed again.
        owner = (
            await session.execute(
                select(Job)
                .where(
                    Job.file_id == media.id,
                    Job.output_path == str(canonical),
                    Job.owns_output.is_(True),
                )
                .order_by(Job.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if owner is not None and (
            owner.source_size_bytes != media.size_bytes
            or owner.source_mtime_ns != media.mtime_ns
        ):
            return canonical, None
        return canonical, existing

    async def _claimed_by_other(
        self, session, media: MediaFile, output_path: Path
    ) -> bool:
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
        return claimed is not None

    async def _untracked_output_exists(
        self, session, media: MediaFile, output_path: Path
    ) -> bool:
        presence = await asyncio.to_thread(inspect_output_path, output_path)
        if presence != "file":
            return False
        owned = (
            await session.execute(
                select(Job.id).where(
                    Job.file_id == media.id,
                    Job.output_path == str(output_path),
                    Job.owns_output.is_(True),
                )
            )
        ).first()
        return owned is None

    async def _conflict_for(
        self, session, media: MediaFile, output_path: Path
    ) -> str | None:
        """Return why this file cannot target `output_path`, if so."""
        # Only a concrete claim blocks: another live file that has already
        # published/adopted this output. Two brand-new same-stem files both
        # start; whichever publishes first owns the path and the other becomes
        # blocked at publish time.
        if await self._claimed_by_other(session, media, output_path):
            return "output path is already assigned to another source"
        if await self._untracked_output_exists(session, media, output_path):
            return "good output path already exists"
        return None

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

    async def record_file_deleted(self, file_id: int) -> str:
        """Mark a source deleted, unless its library root itself is unavailable.

        Both the scanner and the fast watcher go through here, so an unmounted
        share can never be mistaken for "every file was deleted". Returns
        "deleted", "already" (no live row to mark) or "unavailable" (the mount
        guard refused the deletion).
        """
        async with self.db.session() as session:
            media = await session.get(MediaFile, file_id)
            if media is None or media.deleted_at_epoch is not None:
                return "already"
            library = self._library_for(media)
            if library is None:
                return "already"
            library_path = library.path
        if not await asyncio.to_thread(library_root_available, library_path):
            log.error(
                f"Library {library_path} is missing, unreadable or empty; not treating {file_id} as deleted"
            )
            return "unavailable"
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
            return "deleted"
        return "already"

    async def check_file(self, file_id: int) -> str:
        """Re-stat a source for the scanner/runner.

        Returns "unchanged", "changed" (revision bumped), "missing" (marked
        deleted) or "error" (could not stat or deletion was refused by the
        mount guard; callers should not treat as a source change).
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
            status = await self.record_file_deleted(file_id)
            return "error" if status == "unavailable" else "missing"
        if stat.size == size and stat.mtime_ns == mtime_ns:
            return "unchanged"
        await self.record_file_stat(file_id, stat)
        return "changed"

    # ------------------------------------------------------------- recovery

    def _cancel_job(self, job: Job, error_string: str, now: float) -> None:
        job.state = "cancelled"
        job.error_string = error_string
        job.attempt_id = None
        job.worker_id = None
        job.run_after_epoch = None
        job.publish_size_bytes = None
        job.updated_at_epoch = now

    def _output_path_allowed(self, job: Job) -> bool:
        output_dir = self.storage.output_dir
        return output_dir is not None and path_is_within(Path(job.output_path), output_dir)

    async def _resolve_intent_on_row(self, job: Job, now: float) -> str:
        """Inspect and apply one publish intent without moving files.

        Returns "unknown" (storage unavailable, intent kept), "published"
        (job marked finished) or "not_published" (intent cleared).
        """
        size = job.publish_size_bytes
        attempt_id = job.attempt_id
        if size is None:
            return "not_published"
        if attempt_id is None:
            job.publish_size_bytes = None
            job.updated_at_epoch = now
            return "not_published"
        if not await asyncio.to_thread(output_root_available, self.storage.output_dir):
            return "unknown"
        target = Path(job.output_path)
        pending = pending_path_for(target, attempt_id)
        outcome = await asyncio.to_thread(inspect_publish_intent, target, pending, size)
        if outcome == "unknown":
            return "unknown"
        job.publish_size_bytes = None
        job.updated_at_epoch = now
        if outcome == "published":
            job.state = "finished"
            job.owns_output = True
            job.error_string = None
            job.run_after_epoch = None
            job.attempt_id = None
            return "published"
        return "not_published"

    async def recover(self) -> None:
        """Reconcile active jobs after a server restart.

        Recovery never moves files. It records a publication that already
        happened and leaves anything uncertain for the next pass.
        """
        finished_notifications: list[tuple[str, str]] = []
        stop_attempts: list[StopAttempt] = []
        unresolved: set[str] = set()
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
                    original_attempt = job.attempt_id
                    original_worker = job.worker_id
                    original_output = job.output_path
                    if job.publish_size_bytes is not None:
                        if not self._output_path_allowed(job):
                            job.publish_size_bytes = None
                            self._cancel_job(job, "Output directory changed", now)
                            if original_attempt is not None and original_worker is not None:
                                stop_attempts.append(
                                    (original_attempt, original_worker, job.id, original_output)
                                )
                            continue
                        intent_outcome = await self._resolve_intent_on_row(job, now)
                        if intent_outcome == "unknown":
                            # Keep the attempt reserved (without a runner) so
                            # nothing cancels it or deletes the worker's result.
                            if job.attempt_id is not None and job.worker_id is not None:
                                self.state.active_attempts[job.attempt_id] = AttemptRuntime(
                                    attempt_id=job.attempt_id,
                                    job_id=job.id,
                                    worker_id=job.worker_id,
                                )
                                self.state.progress[job.id] = None
                                unresolved.add(job.attempt_id)
                            continue
                        if intent_outcome == "published":
                            finished_notifications.append((media.source_path, job.output_path))
                            if original_attempt is not None and original_worker is not None:
                                stop_attempts.append(
                                    (original_attempt, original_worker, job.id, original_output)
                                )
                            continue
                    if media.deleted_at_epoch is not None:
                        self._cancel_job(job, "Source was deleted", now)
                        if original_attempt is not None and original_worker is not None:
                            stop_attempts.append(
                                (original_attempt, original_worker, job.id, original_output)
                            )
                        continue
                    if job.file_revision != media.revision:
                        # The source changed while the server was down; cancel
                        # this job so reconciliation creates a separate one
                        # instead of overwriting its revision and snapshot.
                        self._cancel_job(job, "Source changed", now)
                        if original_attempt is not None and original_worker is not None:
                            stop_attempts.append(
                                (original_attempt, original_worker, job.id, original_output)
                            )
                        continue
                    if (
                        job.attempt_id is None
                        or job.worker_id is None
                        or job.worker_id not in self.state.workers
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
        for attempt_id, worker_id, job_id, output_path in stop_attempts:
            await self._stop_attempt(
                attempt_id,
                worker_id,
                "Recovered job is no longer active",
                job_id=job_id,
                output_path=Path(output_path),
            )
        await self._sweep_orphan_pending()
        for source_path, output_path in finished_notifications:
            log.info(f"Finished optimizing {source_path} -> {output_path} (recovered publish)")
            self.notifications.notify(
                "Optimization finished",
                f"Finished optimizing {source_path} to {output_path}",
            )
        for attempt_id in list(self.state.active_attempts):
            if attempt_id in unresolved:
                continue
            self._spawn_runner(attempt_id)
        if self.state.active_attempts:
            log.info(f"Recovered {len(self.state.active_attempts)} active job(s) after restart")
        self.wake()

    async def _resolve_publish_intents(self) -> None:
        """Resolve publish intents left on live/active jobs between passes."""
        notifications: list[tuple[str, str]] = []
        stop_attempts: list[StopAttempt] = []
        resume: list[str] = []
        changed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                rows = (
                    await session.execute(
                        select(Job, MediaFile)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(
                            Job.publish_size_bytes.is_not(None),
                            Job.state.in_(ACTIVE_JOB_STATES),
                        )
                    )
                ).all()
                now = now_epoch()
                for job, media in rows:
                    if job.id in self._publishing:
                        continue
                    original_attempt = job.attempt_id
                    original_worker = job.worker_id
                    original_output = job.output_path
                    if not self._output_path_allowed(job):
                        job.publish_size_bytes = None
                        self._cancel_job(job, "Output directory changed", now)
                        changed = True
                        if original_attempt is not None and original_worker is not None:
                            stop_attempts.append(
                                (original_attempt, original_worker, job.id, original_output)
                            )
                        continue
                    intent_outcome = await self._resolve_intent_on_row(job, now)
                    if intent_outcome == "unknown":
                        continue
                    changed = True
                    if intent_outcome == "published":
                        notifications.append((media.source_path, job.output_path))
                        if original_attempt is not None and original_worker is not None:
                            stop_attempts.append(
                                (original_attempt, original_worker, job.id, original_output)
                            )
                        continue
                    if media.deleted_at_epoch is not None:
                        self._cancel_job(job, "Source was deleted", now)
                        if original_attempt is not None and original_worker is not None:
                            stop_attempts.append(
                                (original_attempt, original_worker, job.id, original_output)
                            )
                        continue
                    if job.file_revision != media.revision:
                        self._cancel_job(job, "Source changed", now)
                        if original_attempt is not None and original_worker is not None:
                            stop_attempts.append(
                                (original_attempt, original_worker, job.id, original_output)
                            )
                        continue
                    if (
                        original_attempt is None
                        or original_worker is None
                        or original_worker not in self.state.workers
                    ):
                        job.state = "pending"
                        job.error_string = None
                        job.attempt_id = None
                        job.worker_id = None
                        job.run_after_epoch = now
                        job.updated_at_epoch = now
                        continue
                    runtime = self.state.active_attempts.get(original_attempt)
                    if runtime is None:
                        runtime = AttemptRuntime(
                            attempt_id=original_attempt,
                            job_id=job.id,
                            worker_id=original_worker,
                        )
                        self.state.active_attempts[original_attempt] = runtime
                        self.state.progress[job.id] = None
                    if runtime.task is None:
                        resume.append(original_attempt)
                if changed:
                    await session.commit()
        for attempt_id, worker_id, job_id, output_path in stop_attempts:
            await self._stop_attempt(
                attempt_id,
                worker_id,
                "Publish intent resolved",
                job_id=job_id,
                output_path=Path(output_path),
            )
        for attempt_id in resume:
            if not self.state.stopping:
                self._spawn_runner(attempt_id)
        for source_path, output_path in notifications:
            log.info(f"Finished optimizing {source_path} -> {output_path} (recovered publish)")
            self.notifications.notify(
                "Optimization finished",
                f"Finished optimizing {source_path} to {output_path}",
            )
        if changed:
            self.wake()

    async def _sweep_orphan_pending(self) -> None:
        output_dir = self.storage.output_dir
        if output_dir is None or not await asyncio.to_thread(
            output_root_available, output_dir
        ):
            return
        active = set(self.state.active_attempts)

        def _sweep() -> None:
            try:
                candidates = list(output_dir.rglob("*.pending"))
            except OSError:
                return
            for path in candidates:
                attempt_id = pending_attempt_id(path)
                if attempt_id is not None and attempt_id not in active:
                    safe_unlink(path)

        await asyncio.to_thread(_sweep)

    # ------------------------------------------------------- storage changes

    async def remove_library(self, library_id: int) -> bool:
        """Delete a library and its file/job history after stopping its work."""
        stopped: list[StopAttempt] = []
        async with self.state.state_lock:
            async with self.db.session() as session:
                library = await session.get(Library, library_id)
                if library is None:
                    return False
                active_jobs = (
                    await session.execute(
                        select(Job)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(
                            MediaFile.library_id == library_id,
                            Job.state.in_(ACTIVE_JOB_STATES),
                        )
                    )
                ).scalars().all()
                for job in active_jobs:
                    if job.attempt_id is not None and job.worker_id is not None:
                        stopped.append(
                            (job.attempt_id, job.worker_id, job.id, job.output_path)
                        )
                await session.execute(delete(Library).where(Library.id == library_id))
                await session.commit()
            self.storage.libraries.pop(library_id, None)
        for attempt_id, worker_id, job_id, output_path in stopped:
            await self._stop_attempt(
                attempt_id,
                worker_id,
                "Library was removed",
                job_id=job_id,
                output_path=Path(output_path),
            )
        self.wake()
        return True

    async def change_output_dir(self, new_dir: Path) -> None:
        """Save a new output directory and re-evaluate every live file."""
        changed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                settings = await session.get(AppSettings, 1)
                if settings is None:
                    settings = AppSettings(
                        id=1, transfer_limit_kbps=20000, output_dir=str(new_dir)
                    )
                    session.add(settings)
                else:
                    settings.output_dir = str(new_dir)
                media_rows = (
                    await session.execute(
                        select(MediaFile)
                        .where(MediaFile.deleted_at_epoch.is_(None))
                        .order_by(MediaFile.id)
                    )
                ).scalars().all()
                for media in media_rows:
                    latest = (
                        await session.execute(
                            select(Job)
                            .where(Job.file_id == media.id)
                            .order_by(Job.id.desc())
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if (
                        latest is not None
                        and latest.state == "skipped"
                        and not latest.owns_output
                    ):
                        # Non-4K skips have no output to re-evaluate.
                        continue
                    await session.execute(
                        update(Job)
                        .where(Job.file_id == media.id, Job.owns_output.is_(True))
                        .values(owns_output=False)
                    )
                    media.revision += 1
                    changed = True
                await session.commit()
            self.storage.output_dir = new_dir
        if changed:
            self.wake()

    async def requeue_deleted_outputs(self) -> int:
        """Queue live sources whose latest job's optimized output is gone."""
        if self.storage.output_dir is None:
            return 0
        if not await asyncio.to_thread(output_root_available, self.storage.output_dir):
            log.error("Output directory is unavailable; skipping deleted-output check")
            return 0
        latest_ids = (
            select(func.max(Job.id).label("max_id"))
            .join(MediaFile, Job.file_id == MediaFile.id)
            .where(MediaFile.deleted_at_epoch.is_(None))
            .group_by(Job.file_id)
            .subquery()
        )
        async with self.db.session() as session:
            rows = (
                await session.execute(
                    select(Job.id, Job.file_id, Job.output_path, MediaFile.library_id)
                    .join(latest_ids, Job.id == latest_ids.c.max_id)
                    .join(MediaFile, Job.file_id == MediaFile.id)
                    .where(
                        or_(
                            Job.state == "finished",
                            and_(Job.state == "skipped", Job.owns_output.is_(True)),
                        )
                    )
                )
            ).all()
        if not rows:
            return 0
        available_libraries: dict[int, bool] = {}
        for library_id in {row.library_id for row in rows}:
            info = self.storage.library(library_id)
            available_libraries[library_id] = info is not None and (
                await asyncio.to_thread(library_root_available, info.path)
            )
        candidates: list[tuple[int, int, str]] = []
        for row in rows:
            if not available_libraries.get(row.library_id):
                continue
            if await asyncio.to_thread(path_is_missing, Path(row.output_path)):
                candidates.append((row.id, row.file_id, row.output_path))
        if not candidates:
            return 0
        requeued = 0
        async with self.state.state_lock:
            async with self.db.session() as session:
                for job_id, file_id, output_path in candidates:
                    if self.state.stopping:
                        break
                    media = await session.get(MediaFile, file_id)
                    job = await session.get(Job, job_id)
                    if (
                        media is None
                        or media.deleted_at_epoch is not None
                        or job is None
                        or job.state not in ("finished", "skipped")
                        or (job.state == "skipped" and not job.owns_output)
                        or job.output_path != output_path
                    ):
                        continue
                    latest_id = (
                        await session.execute(
                            select(func.max(Job.id)).where(Job.file_id == file_id)
                        )
                    ).scalar_one_or_none()
                    if latest_id != job.id:
                        continue
                    if not await asyncio.to_thread(
                        path_is_missing, Path(output_path)
                    ):
                        continue
                    await session.execute(
                        update(Job)
                        .where(
                            Job.file_id == file_id,
                            Job.output_path == output_path,
                        )
                        .values(owns_output=False)
                    )
                    media.revision += 1
                    requeued += 1
                if requeued:
                    await session.commit()
        if requeued:
            log.info(
                f"Re-queued {requeued} file(s) whose optimized output was deleted"
            )
            self.wake()
        return requeued

    # --------------------------------------------------------------- probes

    async def _start_probes(self) -> None:
        slots = self._probe_slots_free()
        if slots <= 0:
            return
        current = now_epoch()
        filters = [
            MediaFile.deleted_at_epoch.is_(None),
            Job.file_revision == MediaFile.revision,
            Job.state == "pending",
            Job.run_after_epoch.is_not(None),
            Job.run_after_epoch <= current,
        ]
        if self._probing_jobs:
            filters.append(Job.id.notin_(self._probing_jobs))
        async with self.db.session() as session:
            candidates = (
                await session.execute(
                    select(Job.id)
                    .join(MediaFile, Job.file_id == MediaFile.id)
                    .where(*filters)
                    .order_by(Job.id)
                    .limit(slots)
                )
            ).scalars().all()
        for job_id in candidates:
            if self.state.stopping:
                return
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
            library_path = library.path if library is not None else None
            loop = asyncio.get_running_loop()
            try:
                probe: MediaProbeInfo | None = await loop.run_in_executor(
                    self._probe_executor, probe_media_file, source_path
                )
                probe_exc: Exception | None = None
            except Exception as exc:
                probe = None
                probe_exc = exc
            if probe is None and library_path is not None and not await asyncio.to_thread(
                library_root_available, library_path
            ):
                # The library itself is unavailable (e.g. unmounted share): this
                # says nothing about the file, so stay pending without penalty.
                log.error(
                    f"Library {library_path} is unavailable; postponing probe of {source_path}"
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
                        # Keep failure_count: automatic retries are probed again,
                        # so resetting it here would make the retry limit unreachable.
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
            # A slot just freed up; let the manager start the next probe.
            self.wake()

    # ------------------------------------------------------------- dispatch

    def available_workers(self) -> list[WorkerRuntime]:
        busy = {ar.worker_id for ar in self.state.active_attempts.values()}
        now = time.monotonic()
        available: list[WorkerRuntime] = []
        for runtime in self.state.workers.values():
            if runtime.updating:
                continue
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

    async def _set_queued_reason(self, reason: str) -> None:
        async with self.state.state_lock:
            async with self.db.session() as session:
                result = await session.execute(
                    update(Job)
                    .where(
                        Job.state == "queued",
                        Job.attempt_id.is_(None),
                        or_(Job.error_string.is_(None), Job.error_string != reason),
                    )
                    .values(error_string=reason, updated_at_epoch=now_epoch())
                )
                if getattr(result, "rowcount", 0):
                    await session.commit()

    async def _clear_queued_reason(self, reason: str) -> None:
        async with self.state.state_lock:
            async with self.db.session() as session:
                result = await session.execute(
                    update(Job)
                    .where(
                        Job.state == "queued",
                        Job.attempt_id.is_(None),
                        Job.error_string == reason,
                    )
                    .values(error_string=None, updated_at_epoch=now_epoch())
                )
                if getattr(result, "rowcount", 0):
                    await session.commit()

    async def _dispatch_available(self) -> None:
        if not await asyncio.to_thread(output_root_available, self.storage.output_dir):
            await self._set_queued_reason(OUTPUT_UNAVAILABLE_REASON)
            return
        await self._clear_queued_reason(OUTPUT_UNAVAILABLE_REASON)
        while not self.state.stopping:
            dispatched = False
            async with self.state.state_lock:
                # Recompute eligibility under the lock so worker changes
                # cannot invalidate it before the attempt is reserved.
                available = self.available_workers()
                if not available:
                    return
                async with self.db.session() as session:
                    candidates = (
                        await session.execute(
                            select(Job)
                            .join(MediaFile, Job.file_id == MediaFile.id)
                            .where(
                                Job.state == "queued",
                                Job.attempt_id.is_(None),
                                MediaFile.deleted_at_epoch.is_(None),
                                Job.file_revision == MediaFile.revision,
                            )
                            .order_by(Job.id)
                        )
                    ).scalars().all()
                    chosen_job: Job | None = None
                    chosen_worker: WorkerRuntime | None = None
                    reason_changed = False
                    for job in candidates:
                        worker = next(
                            (w for w in available if self._fits(w, job.source_size_bytes)),
                            None,
                        )
                        if worker is not None:
                            chosen_job, chosen_worker = job, worker
                            break
                        reason = "No available worker has enough free disk space"
                        if job.error_string != reason:
                            # Explain why it is waiting; do not count a failure.
                            job.error_string = reason
                            job.updated_at_epoch = now_epoch()
                            reason_changed = True
                    if chosen_job is None or chosen_worker is None:
                        if reason_changed:
                            await session.commit()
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
                if attempt.worker_id != runtime.id:
                    continue
                if attempt.downloaded:
                    # The result is already downloaded; the worker is no
                    # longer needed to finish publishing it.
                    continue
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

    async def release_worker_attempts(self, worker_id: int, reason: str) -> None:
        """Requeue work on a worker before its connection details are changed."""
        for attempt in list(self.state.active_attempts.values()):
            if attempt.worker_id == worker_id:
                await self.release(attempt.attempt_id, reason)

    # ------------------------------------------------------------ runner API

    async def _load_attempt_info_with_retry(self, attempt_id: str) -> AttemptInfo | None:
        for attempt in range(3):
            try:
                return await self.load_attempt_info(attempt_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                if attempt == 2:
                    raise
                await asyncio.sleep(0.1)
        return None

    def _spawn_runner(self, attempt_id: str) -> None:
        runtime = self.state.active_attempts.get(attempt_id)
        if runtime is None:
            return
        job_id = runtime.job_id

        async def _guarded() -> None:
            info: AttemptInfo | None = None
            try:
                info = await self._load_attempt_info_with_retry(attempt_id)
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
                    await self.release(attempt_id, "Could not prepare attempt")
            finally:
                # Always forget the runtime entry, even when preparation failed
                # before an AttemptInfo existed, or the worker stays "busy".
                self._forget_attempt(attempt_id, job_id)

        task = asyncio.create_task(_guarded(), name=f"attempt-{attempt_id}")
        runtime.task = task
        self._runner_tasks.add(task)
        task.add_done_callback(self._runner_tasks.discard)

    def _forget_attempt(self, attempt_id: str, job_id: int) -> None:
        self.state.active_attempts.pop(attempt_id, None)
        if not any(ar.job_id == job_id for ar in self.state.active_attempts.values()):
            self.state.progress.pop(job_id, None)

    def _schedule_pending_cleanup(
        self, task: asyncio.Task[None] | None, pending_path: Path
    ) -> None:
        """Unlink a pending file only after its runner (and any thread write) ended."""

        async def _cleanup() -> None:
            if task is not None and not task.done() and task is not asyncio.current_task():
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            await asyncio.to_thread(safe_unlink, pending_path)

        cleanup = asyncio.create_task(_cleanup(), name=f"cleanup-{pending_path.name}")
        self._cleanup_tasks.add(cleanup)
        cleanup.add_done_callback(self._cleanup_tasks.discard)

    async def _dispose_attempt(
        self,
        attempt_id: str,
        job_id: int | None,
        *,
        worker_id: int | None = None,
        pending_path: Path | None = None,
        delete_worker_job: bool = True,
    ) -> None:
        runtime = self.state.active_attempts.pop(attempt_id, None)
        if job_id is None and runtime is not None:
            job_id = runtime.job_id
        if worker_id is None and runtime is not None:
            worker_id = runtime.worker_id
        task = runtime.task if runtime is not None else None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        if worker_id is not None and delete_worker_job and not self.state.stopping:
            await self.worker_pool.delete_job(worker_id, attempt_id)
        if job_id is not None and not any(
            ar.job_id == job_id for ar in self.state.active_attempts.values()
        ):
            self.state.progress.pop(job_id, None)
        if pending_path is not None:
            self._schedule_pending_cleanup(task, pending_path)

    async def _stop_attempt(
        self,
        attempt_id: str,
        worker_id: int,
        reason: str,
        *,
        job_id: int | None = None,
        output_path: Path | None = None,
    ) -> None:
        pending = (
            pending_path_for(output_path, attempt_id) if output_path is not None else None
        )
        await self._dispose_attempt(
            attempt_id,
            job_id,
            worker_id=worker_id,
            pending_path=pending,
        )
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

    async def output_storage_ready(self, output_path: Path) -> bool:
        output_dir = self.storage.output_dir
        if output_dir is None or not path_is_within(output_path, output_dir):
            return False
        return await asyncio.to_thread(output_root_available, output_dir)

    def mark_downloaded(self, attempt_id: str) -> None:
        runtime = self.state.active_attempts.get(attempt_id)
        if runtime is not None:
            runtime.downloaded = True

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
        output_path: str | None = None
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = (
                    await session.execute(select(Job).where(Job.attempt_id == attempt_id))
                ).scalar_one_or_none()
                if job is None or job.publish_size_bytes is not None:
                    # An unresolved publish intent is owned by complete() or
                    # _resolve_publish_intents() and must not be disturbed.
                    return
                job_id = job.id
                output_path = job.output_path
                now = now_epoch()
                job.state = "pending"
                job.attempt_id = None
                job.worker_id = None
                job.error_string = None
                job.publish_size_bytes = None
                job.run_after_epoch = now + delay_seconds
                job.updated_at_epoch = now
                await session.commit()
        pending = (
            pending_path_for(Path(output_path), attempt_id)
            if output_path is not None
            else None
        )
        await self._dispose_attempt(attempt_id, job_id, pending_path=pending)
        if avoid_worker_id is not None:
            worker = self.state.workers.get(avoid_worker_id)
            if worker is not None:
                worker.cooldown_until = time.monotonic() + 5.0
        log.warning(f"Requeued job {job_id}: {reason}")
        self.wake()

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
                    or job.publish_size_bytes is not None
                ):
                    return
                now = now_epoch()
                job.failure_count += 1
                job.state = "failed"
                job.error_string = error_string
                job.attempt_id = None
                job.worker_id = info.worker_id
                job.publish_size_bytes = None
                job.updated_at_epoch = now
                if job.failure_count < self.settings.max_processing_tries:
                    job.run_after_epoch = now + self.settings.scan_interval_seconds
                else:
                    job.run_after_epoch = None
                    failed_for_good = True
                await session.commit()
        await self._dispose_attempt(
            info.attempt_id,
            info.job_id,
            worker_id=info.worker_id,
            pending_path=pending_path_for(info.output_path, info.attempt_id),
        )
        if failed_for_good:
            log.error(f"Optimization failed for {info.source_path}: {error_string}")
            self.notifications.notify(
                "Optimization failed",
                f"Failed to optimize {info.source_path}: {error_string}",
            )
        else:
            log.warning(f"Optimization attempt failed for {info.source_path}: {error_string}")
        self.wake()

    @staticmethod
    def _pending_copy_complete(pending_path: Path, result_size: int) -> bool:
        try:
            return pending_path.is_file() and pending_path.stat().st_size == result_size
        except OSError:
            return False

    async def complete(
        self, info: AttemptInfo, result_size: int, pending_path: Path
    ) -> CompleteResult:
        """Validate the source and publish the downloaded result.

        Returns what the runner should do next. Storage outages wait without
        losing finished work; conflicts block the job without using retries.
        """
        action: str | None = None
        message: str | None = None
        move_plan: tuple[Path, Path, bool, str] | None = None
        output_path = str(info.output_path)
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
                    return DONE
                now = now_epoch()
                if job.publish_size_bytes is not None:
                    if not self._output_path_allowed(job):
                        job.publish_size_bytes = None
                        self._cancel_job(job, "Output directory changed", now)
                        await session.commit()
                        action = "dispose"
                    else:
                        intent_outcome = await self._resolve_intent_on_row(job, now)
                        if intent_outcome == "unknown":
                            return WAIT
                        await session.commit()
                        if intent_outcome == "published":
                            output_path = job.output_path
                            action = "published"
                        # "not_published": intent cleared; continue normally.
                if action is None:
                    stat_error = False
                    try:
                        stat = await asyncio.to_thread(stat_file, info.source_path)
                    except OSError:
                        stat = None
                        stat_error = True
                    if not stat_error and stat is None:
                        library = self._library_for(media)
                        if library is None or not await asyncio.to_thread(
                            library_root_available, library.path
                        ):
                            log.error(
                                f"Library for {info.source_path} is unavailable; postponing completion"
                            )
                            stat_error = True
                    if stat_error:
                        action = "wait"
                    elif stat is None:
                        media.deleted_at_epoch = now
                        self._cancel_job(job, "Source was deleted", now)
                        await session.commit()
                        action = "dispose"
                    elif stat.size != info.source_size_bytes or stat.mtime_ns != info.source_mtime_ns:
                        media.size_bytes = stat.size
                        media.mtime_ns = stat.mtime_ns
                        media.revision += 1
                        self._cancel_job(job, "Source changed", now)
                        await session.commit()
                        action = "dispose"
                    elif (
                        job.file_revision != media.revision
                        or media.deleted_at_epoch is not None
                    ):
                        self._cancel_job(job, "Source changed", now)
                        await session.commit()
                        action = "dispose"
                    elif not await asyncio.to_thread(
                        output_root_available, self.storage.output_dir
                    ):
                        log.error(
                            f"Output directory is unavailable; postponing completion of {info.source_path}"
                        )
                        action = "wait"
                    elif not await asyncio.to_thread(
                        self._pending_copy_complete, pending_path, result_size
                    ):
                        action = "redownload"
                        message = f"Incomplete result copy: expected {result_size} bytes"
                    else:
                        conflict: str | None = None
                        owned = False
                        try:
                            owned = await self._publish_conflict_check(session, job)
                        except OutputConflict as exc:
                            conflict = str(exc)
                        if conflict is not None:
                            self._block_job(job, conflict, now)
                            log.error(
                                f"Skipping {info.source_path}: {conflict}: {job.output_path}"
                            )
                            await session.commit()
                            action = "dispose"
                        else:
                            # Persist the publish intent before renaming so a
                            # crash after the rename can be reconciled.
                            job.publish_size_bytes = result_size
                            job.updated_at_epoch = now
                            try:
                                await session.commit()
                            except Exception:
                                await session.rollback()
                                log.exception(
                                    f"Could not record publish intent for job {info.job_id}"
                                )
                                action = "retry_publish"
                                message = "Could not record publish intent"
                            else:
                                target = Path(job.output_path)
                                output_path = job.output_path
                                move_plan = (pending_path, target, owned, output_path)
                                self._publishing.add(info.job_id)
                                action = "move"
        if action == "wait":
            return WAIT
        if action == "redownload":
            runtime = self.state.active_attempts.get(info.attempt_id)
            if runtime is not None:
                runtime.downloaded = False
            return CompleteResult("redownload", message)
        if action == "retry_publish":
            return CompleteResult("retry_publish", message)
        if action == "dispose":
            await self._dispose_attempt(
                info.attempt_id,
                info.job_id,
                worker_id=info.worker_id,
                pending_path=pending_path,
            )
            self.wake()
            return DONE
        if action == "published":
            await self._dispose_attempt(
                info.attempt_id,
                info.job_id,
                worker_id=info.worker_id,
                pending_path=pending_path,
            )
            log.info(f"Finished optimizing {info.source_path} -> {output_path}")
            self.notifications.notify(
                "Optimization finished",
                f"Finished optimizing {info.source_path} to {output_path}",
            )
            self.wake()
            return DONE
        if action != "move" or move_plan is None:
            return DONE
        pending, target, owned, output_path = move_plan
        conflict = None
        publish_error: OSError | None = None
        try:
            try:
                if owned:
                    await await_blocking(pending.replace, target)
                else:
                    await await_blocking(
                        publish_no_overwrite, pending, target, info.attempt_id
                    )
            except FileExistsError:
                conflict = "good output path already exists"
            except OutputConflict as exc:
                conflict = str(exc)
            except OSError as exc:
                publish_error = exc
        finally:
            self._publishing.discard(info.job_id)
        if conflict is not None:
            async with self.state.state_lock:
                async with self.db.session() as session:
                    job = await session.get(Job, info.job_id)
                    if (
                        job is not None
                        and job.attempt_id == info.attempt_id
                        and job.state in ACTIVE_JOB_STATES
                    ):
                        job.publish_size_bytes = None
                        self._block_job(job, conflict, now_epoch())
                        log.error(
                            f"Skipping {info.source_path}: {conflict}: {job.output_path}"
                        )
                        try:
                            await session.commit()
                        except Exception:
                            await session.rollback()
                            log.exception(f"Could not record conflict for job {info.job_id}")
            await self._dispose_attempt(
                info.attempt_id,
                info.job_id,
                worker_id=info.worker_id,
                pending_path=pending,
            )
            self.wake()
            return DONE
        if publish_error is not None:
            storage_ok = await asyncio.to_thread(
                output_root_available, self.storage.output_dir
            )
            if not storage_ok:
                log.error(
                    f"Output directory is unavailable; postponing publication of {info.source_path}"
                )
                return WAIT
            async with self.state.state_lock:
                async with self.db.session() as session:
                    job = await session.get(Job, info.job_id)
                    if (
                        job is not None
                        and job.attempt_id == info.attempt_id
                        and job.state in ACTIVE_JOB_STATES
                    ):
                        job.publish_size_bytes = None
                        job.updated_at_epoch = now_epoch()
                        try:
                            await session.commit()
                        except Exception:
                            await session.rollback()
                            log.exception(
                                f"Could not clear publish intent for job {info.job_id}"
                            )
            return CompleteResult("retry_publish", f"Could not publish result: {publish_error}")
        published_ok = False
        commit_failed = False
        async with self.state.state_lock:
            async with self.db.session() as session:
                job = await session.get(Job, info.job_id)
                if (
                    job is None
                    or job.attempt_id != info.attempt_id
                    or job.state not in ACTIVE_JOB_STATES
                ):
                    commit_failed = True
                    log.warning(f"Published job {info.job_id} after it was superseded")
                else:
                    job.state = "finished"
                    job.owns_output = True
                    job.publish_size_bytes = None
                    job.error_string = None
                    job.run_after_epoch = None
                    job.attempt_id = None
                    job.worker_id = (
                        info.worker_id if info.worker_id in self.state.workers else None
                    )
                    job.updated_at_epoch = now_epoch()
                    output_path = job.output_path
                    try:
                        await session.commit()
                        published_ok = True
                    except Exception:
                        await session.rollback()
                        log.exception(
                            f"Published job {info.job_id} but could not record completion; "
                            "intent kept for recovery"
                        )
                        commit_failed = True
        if commit_failed:
            # Leave the publish intent and the worker's result for the next
            # pass; do not unlink anything or delete the worker job here.
            return DONE
        if published_ok:
            await self._dispose_attempt(
                info.attempt_id,
                info.job_id,
                worker_id=info.worker_id,
                pending_path=pending,
            )
            log.info(f"Finished optimizing {info.source_path} -> {output_path}")
            self.notifications.notify(
                "Optimization finished",
                f"Finished optimizing {info.source_path} to {output_path}",
            )
        self.wake()
        return DONE

    def _block_job(self, job: Job, conflict: str, now: float) -> None:
        job.state = "blocked"
        job.error_string = conflict
        job.attempt_id = None
        job.run_after_epoch = now + self.settings.scan_interval_seconds
        job.publish_size_bytes = None
        job.updated_at_epoch = now

    async def _publish_conflict_check(self, session, job: Job) -> bool:
        """Return True when this file already owns the target (replace allowed)."""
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
        owned_here = (
            await session.execute(
                select(Job.id).where(
                    Job.file_id == job.file_id,
                    Job.output_path == str(target),
                    Job.owns_output.is_(True),
                )
            )
        ).first()
        if owned_here is not None:
            return True
        if await asyncio.to_thread(inspect_output_path, target) == "file":
            raise OutputConflict("good output path already exists")
        return False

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
                            Job.file_revision == MediaFile.revision,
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
                row = (
                    await session.execute(
                        select(Job, MediaFile)
                        .join(MediaFile, Job.file_id == MediaFile.id)
                        .where(Job.id == job_id)
                    )
                ).first()
                if row is None:
                    return False
                job, media = row
                if (
                    job.state != "failed"
                    or media.deleted_at_epoch is not None
                    or job.file_revision != media.revision
                ):
                    return False
                job.state = "pending"
                job.failure_count = 0
                job.error_string = None
                job.run_after_epoch = now_epoch()
                job.updated_at_epoch = now_epoch()
                await session.commit()
        self.wake()
        return True
