from __future__ import annotations

import asyncio
import errno
import hashlib
import logging
import shutil
from pathlib import Path

from optimizerr import PROTOCOL_VERSION, __version__
from optimizerr.config import WorkerSettings
from optimizerr.shared.models import (
    WorkerJobSpec,
    WorkerJobStatus,
    WorkerStatusResponse,
)
from optimizerr.shared.progress import progress_contract
from optimizerr.worker.job import (
    ATTEMPT_ID_RE,
    MIN_FREE_MARGIN_BYTES,
    WorkerHttpError,
    WorkerJobRuntime,
    load_job_manifest,
)
from optimizerr.worker.transcoder import Transcoder

log = logging.getLogger(f"optimizerr.{__name__}")

_NO_SPACE_ERRNOS = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}


def _raise_if_no_space(exc: OSError) -> None:
    if exc.errno in _NO_SPACE_ERRNOS:
        raise WorkerHttpError(
            507, f"Insufficient disk space on worker: {exc}"
        ) from exc


class WorkerManager:
    """Runs at most one job at a time and persists it so restarts can recover."""

    def __init__(self, settings: WorkerSettings) -> None:
        self.settings = settings
        self.work_dir = settings.worker_work_dir
        self.jobs_dir = self.work_dir / "jobs"
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
        self.current: WorkerJobRuntime | None = None
        self._lock = asyncio.Lock()
        self._closing = False

    def _start_transcoder(self, rt: WorkerJobRuntime) -> None:
        rt.task = asyncio.create_task(
            Transcoder(rt).run(), name=f"transcode-{rt.attempt_id}"
        )

    async def load(self) -> None:
        """Reload a job left behind by a previous worker process."""
        async with self._lock:
            self.jobs_dir.mkdir(parents=True, exist_ok=True)
            candidates: list[tuple[float, Path]] = []
            for directory in self.jobs_dir.iterdir():
                manifest = directory / "manifest.json"
                if directory.is_dir() and manifest.is_file():
                    candidates.append((manifest.stat().st_mtime, directory))
                else:
                    shutil.rmtree(directory, ignore_errors=True)
            if not candidates:
                return
            candidates.sort(key=lambda item: item[0], reverse=True)
            chosen: Path | None = None
            rt: WorkerJobRuntime | None = None
            for _, directory in candidates:
                try:
                    rt = load_job_manifest(directory)
                except Exception as exc:
                    log.warning(f"Discarding worker job with unreadable manifest {directory}: {exc}")
                    shutil.rmtree(directory, ignore_errors=True)
                    continue
                chosen = directory
                break
            if rt is None or chosen is None:
                return
            # A worker only ever owns one job, so any other leftovers are stale.
            for _, directory in candidates:
                if directory != chosen:
                    shutil.rmtree(directory, ignore_errors=True)

            spec = rt.spec
            source_size = rt.source_path.stat().st_size if rt.source_path.exists() else 0
            if spec.source_size_bytes > 0 and source_size > spec.source_size_bytes:
                source_size = 0
                rt.source_path.unlink(missing_ok=True)

            if rt.state == "transcoded":
                if rt.result_path.is_file():
                    actual_size = rt.result_path.stat().st_size
                    if rt.result_size_bytes is None or rt.result_size_bytes == actual_size:
                        rt.result_size_bytes = actual_size
                        rt.progress = progress_contract(
                            "seconds", spec.duration_seconds, spec.duration_seconds, 0.0
                        )
                        self.current = rt
                        log.info(f"Reloaded completed job {rt.attempt_id} awaiting pickup")
                        return
                    log.warning(
                        f"Discarding completed job {rt.attempt_id}: result size {actual_size} "
                        f"does not match manifest {rt.result_size_bytes}"
                    )
                else:
                    log.warning(f"Discarding completed job {rt.attempt_id}: result file is missing")
                shutil.rmtree(chosen, ignore_errors=True)
                return

            # Only trust data confirmed durable in the manifest and present on disk.
            received = min(max(rt.received_bytes, 0), source_size)
            rt.received_bytes = received
            source_complete = received == spec.source_size_bytes

            if rt.state == "failed":
                self.current = rt
                log.info(f"Reloaded failed job {rt.attempt_id}")
                return
            if rt.state == "cancelled":
                shutil.rmtree(chosen, ignore_errors=True)
                return

            rt.result_size_bytes = None
            rt.error_string = None
            if not source_complete:
                rt.state = "receiving"
                rt.progress = progress_contract(
                    "bytes", rt.received_bytes, spec.source_size_bytes, None
                )
                rt.write_manifest()
                self.current = rt
                log.info(
                    f"Resumed incomplete upload for job {rt.attempt_id} at {rt.received_bytes} bytes"
                )
                return

            # Source is complete; any unfinished transcode starts over.
            rt.received_bytes = spec.source_size_bytes
            rt.state = "transcoding"
            rt.progress = progress_contract("seconds", 0.0, spec.duration_seconds, None)
            rt.result_temp_path.unlink(missing_ok=True)
            rt.result_path.unlink(missing_ok=True)
            rt.write_manifest()
            self.current = rt
            log.info(f"Restarting interrupted transcode for job {rt.attempt_id}")
            self._start_transcoder(rt)

    async def shutdown(self) -> None:
        self._closing = True
        rt = self.current
        if rt is None:
            return
        rt.shutting_down = True
        process = rt.process
        if process is not None and process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        if rt.task is not None:
            try:
                await rt.task
            except Exception:
                log.exception("Error while stopping worker task")

    async def status(self) -> WorkerStatusResponse:
        async with self._lock:
            rt = self.current
            job = rt.to_status() if rt is not None else None
        free = shutil.disk_usage(self.work_dir).free
        return WorkerStatusResponse(
            protocol_version=PROTOCOL_VERSION,
            version=__version__,
            worker_name=self.settings.worker_name,
            free_disk_bytes=free,
            job=job,
        )

    async def _job_for(self, attempt_id: str) -> WorkerJobRuntime:
        if not ATTEMPT_ID_RE.match(attempt_id):
            raise WorkerHttpError(400, "Invalid attempt id")
        if self.current is None or self.current.attempt_id != attempt_id:
            raise WorkerHttpError(404, "Job not found")
        return self.current

    async def get_job_status(self, attempt_id: str) -> WorkerJobStatus:
        async with self._lock:
            return (await self._job_for(attempt_id)).to_status()

    async def create_job(self, attempt_id: str, spec: WorkerJobSpec) -> WorkerJobStatus:
        if not ATTEMPT_ID_RE.match(attempt_id):
            raise WorkerHttpError(400, "Invalid attempt id")
        async with self._lock:
            rt = self.current
            if rt is not None:
                if rt.attempt_id == attempt_id:
                    return rt.to_status()
                if rt.state not in ("failed",):
                    raise WorkerHttpError(
                        409,
                        f"Worker is busy with job {rt.attempt_id} ({rt.state})",
                    )
                # A failed job never needs to keep occupying the worker.
                self._discard_current_locked()

            needed = spec.source_size_bytes + max(
                MIN_FREE_MARGIN_BYTES, spec.source_size_bytes // 2
            )
            free = shutil.disk_usage(self.work_dir).free
            if free < needed:
                raise WorkerHttpError(
                    507,
                    f"Insufficient disk space on worker: need {needed} bytes, have {free}",
                )

            directory = self.jobs_dir / attempt_id
            shutil.rmtree(directory, ignore_errors=True)
            directory.mkdir(parents=True)
            rt = WorkerJobRuntime(
                attempt_id=attempt_id,
                spec=spec,
                directory=directory,
                state="receiving",
                progress=progress_contract(
                    "bytes", 0.0, float(spec.source_size_bytes), None
                ),
                received_bytes=0,
            )
            rt.source_path.touch()
            rt.write_manifest()
            self.current = rt
            log.info(
                f"Accepted job {attempt_id}: {spec.source_name} ({spec.source_size_bytes} bytes)"
            )
            return rt.to_status()

    def _discard_current_locked(self) -> None:
        rt = self.current
        self.current = None
        if rt is not None:
            shutil.rmtree(rt.directory, ignore_errors=True)

    async def accept_chunk(
        self,
        attempt_id: str,
        *,
        offset: int,
        data: bytes,
        sha256_hex: str,
    ) -> None:
        start_transcode: WorkerJobRuntime | None = None
        async with self._lock:
            rt = await self._job_for(attempt_id)
            if rt.state != "receiving":
                raise WorkerHttpError(
                    409,
                    f"Job is not accepting source data (state={rt.state})",
                    code="state",
                )
            if offset != rt.received_bytes:
                raise WorkerHttpError(
                    409,
                    "Offset mismatch",
                    received_bytes=rt.received_bytes,
                    code="offset",
                )
            if offset + len(data) > rt.spec.source_size_bytes:
                raise WorkerHttpError(400, "Chunk extends beyond expected source size")
            actual_sha = hashlib.sha256(data).hexdigest()
            if actual_sha.lower() != sha256_hex.strip().lower():
                raise WorkerHttpError(400, "Chunk checksum mismatch")

            try:
                await asyncio.to_thread(rt.append_source_chunk, offset, data)
            except OSError as exc:
                _raise_if_no_space(exc)
                raise
            previous_progress = rt.progress
            rt.received_bytes = offset + len(data)
            rt.progress = progress_contract(
                "bytes", float(rt.received_bytes), float(rt.spec.source_size_bytes), None
            )
            if rt.received_bytes >= rt.spec.source_size_bytes:
                rt.state = "transcoding"
                rt.progress = progress_contract(
                    "seconds", 0.0, rt.spec.duration_seconds, None
                )
                rt.result_temp_path.unlink(missing_ok=True)
                start_transcode = rt
            try:
                rt.write_manifest()
            except OSError as exc:
                # Stay ready to receive this chunk again.
                rt.received_bytes = offset
                rt.state = "receiving"
                rt.progress = previous_progress
                _raise_if_no_space(exc)
                raise

        if start_transcode is not None and start_transcode.task is None:
            self._start_transcoder(start_transcode)

    async def cancel_job(self, attempt_id: str) -> None:
        if not ATTEMPT_ID_RE.match(attempt_id):
            raise WorkerHttpError(400, "Invalid attempt id")
        async with self._lock:
            rt = self.current
            if rt is None or rt.attempt_id != attempt_id:
                return
            rt.shutting_down = True
            process = rt.process
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            task = rt.task
        if task is not None:
            try:
                await task
            except Exception:
                log.exception("Error while cancelling worker task")
        async with self._lock:
            if self.current is not None and self.current.attempt_id == attempt_id:
                self._discard_current_locked()
                log.info(f"Cancelled and removed job {attempt_id}")

    async def result_descriptor(self, attempt_id: str) -> tuple[Path, int]:
        async with self._lock:
            rt = await self._job_for(attempt_id)
            if rt.state != "transcoded" or not rt.result_path.is_file():
                raise WorkerHttpError(
                    404, f"Result is not available (state={rt.state})"
                )
            return rt.result_path, rt.result_path.stat().st_size
