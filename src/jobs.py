from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from media import MediaSourceInfo
from stats import (
    JobBaseContract,
    JobContract,
    ProgressContract,
    ProgressUnit,
    StatsResponseContract,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class QueuedState:
    state: Literal["queued"] = "queued"


@dataclass(frozen=True)
class StartingState:
    state: Literal["starting"] = "starting"


@dataclass(frozen=True)
class CopyLocalState:
    progress_current_bytes: float
    progress_total_bytes: float
    progress_eta_seconds: float | None
    state: Literal["copy_local"] = "copy_local"


@dataclass(frozen=True)
class FfmpegState:
    progress_current_seconds: float
    progress_total_seconds: float
    progress_eta_seconds: float | None
    state: Literal["ffmpeg"] = "ffmpeg"


@dataclass(frozen=True)
class CopyRemoteState:
    progress_current_bytes: float
    progress_total_bytes: float
    progress_eta_seconds: float | None
    state: Literal["copy_remote"] = "copy_remote"


@dataclass(frozen=True)
class FinishedState:
    state: Literal["finished"] = "finished"


@dataclass(frozen=True)
class FailedState:
    error_string: str
    state: Literal["failed"] = "failed"


type ProcessingState = (
    QueuedState
    | StartingState
    | CopyLocalState
    | FfmpegState
    | CopyRemoteState
    | FinishedState
    | FailedState
)

ACTIVE_STATES = (StartingState, CopyLocalState, FfmpegState, CopyRemoteState)


def progress_contract(
    unit: ProgressUnit,
    processed: float,
    total: float,
    eta_seconds: float | None,
) -> ProgressContract:
    percent: float | None = None
    if total > 0:
        raw_percent = max(0.0, min(100.0, processed / total * 100.0))
        percent = round(raw_percent, 2) if math.isfinite(raw_percent) else None

    rounded_eta: float | None = None
    if eta_seconds is not None and math.isfinite(eta_seconds):
        rounded_eta = round(max(0.0, eta_seconds), 2)

    return {
        "unit": unit,
        "processed": round(processed, 2),
        "total": round(total, 2),
        "percent": percent,
        "eta_seconds": rounded_eta,
    }


@dataclass
class Job:
    media: MediaSourceInfo
    state: ProcessingState = field(default_factory=QueuedState)
    processing_tries: int = 0
    retry_at: float = 0.0
    claimed: bool = False

    def to_contract(self) -> JobContract:
        base: JobBaseContract = {
            "source_path": str(self.media.source),
            "display_name": self.media.source.name,
            "size_bytes": self.media.size_bytes,
            "processing_tries": self.processing_tries,
        }
        state = self.state

        if isinstance(state, QueuedState):
            return {**base, "state": "queued"}
        if isinstance(state, StartingState):
            return {**base, "state": "starting"}
        if isinstance(state, CopyLocalState):
            return {
                **base,
                "state": "copy_local",
                "progress": progress_contract(
                    "bytes",
                    state.progress_current_bytes,
                    state.progress_total_bytes,
                    state.progress_eta_seconds,
                ),
            }
        if isinstance(state, FfmpegState):
            return {
                **base,
                "state": "ffmpeg",
                "progress": progress_contract(
                    "seconds",
                    state.progress_current_seconds,
                    state.progress_total_seconds,
                    state.progress_eta_seconds,
                ),
            }
        if isinstance(state, CopyRemoteState):
            return {
                **base,
                "state": "copy_remote",
                "progress": progress_contract(
                    "bytes",
                    state.progress_current_bytes,
                    state.progress_total_bytes,
                    state.progress_eta_seconds,
                ),
            }
        if isinstance(state, FinishedState):
            return {**base, "state": "finished"}
        return {**base, "state": "failed", "error_string": state.error_string}


class JobStore:
    """Thread-safe master queue and state store for all known media jobs."""

    def __init__(
        self,
        notify_update: Callable[[MediaSourceInfo, ProcessingState], None] | None = None,
        retry_delay_seconds: float = 300.0,
    ) -> None:
        self._condition = threading.Condition()
        self._jobs: dict[Path, Job] = {}
        self._revision = 0
        self._notify_update = notify_update
        self.retry_delay_seconds = retry_delay_seconds

    def _notify(self, media_file: MediaSourceInfo, state: ProcessingState) -> None:
        if self._notify_update is None:
            return
        try:
            self._notify_update(media_file, state)
        except Exception:
            log.exception(f"Error in job update callback for {media_file.source}")

    def _invalidate_intermediates(
        self,
        media_file: MediaSourceInfo,
        include_optimized: bool = False,
    ) -> None:
        paths = [*media_file.all_temp_paths, media_file.optimized_path] if include_optimized else media_file.all_temp_paths
        for path in paths:
            try:
                path.unlink(missing_ok=True)
            except OSError as e:
                log.warning(f"Failed to remove outdated file {path}: {e}")

    def is_busy(self, source: Path) -> bool:
        with self._condition:
            job = self._jobs.get(source)
            return job is not None and (job.claimed or isinstance(job.state, ACTIVE_STATES))

    def enqueue(self, media_file: MediaSourceInfo) -> bool:
        with self._condition:
            existing = self._jobs.get(media_file.source)
            if existing is None:
                # We haven't seen this file yet.
                self._jobs[media_file.source] = Job(media=media_file)
                self._revision += 1
                self._condition.notify_all()
            else:
                if existing.media.source_version == media_file.source_version:
                    # The source version hasn't changed, so we don't need to enqueue it again.
                    return False

                if existing.claimed or isinstance(existing.state, ACTIVE_STATES):
                    # This job is currently in progress. We will ignore it now and try to add it again on the next go around.
                    return False

                # If we get here, then a file was found that belongs to a job we've seen before, but it is different than what is stored in the job.
                # We need to go clean up any intermediates related to the old media before updating the job.
                was_finished = isinstance(existing.state, FinishedState)
                old_media = existing.media
                existing.media = media_file
                existing.state = QueuedState()
                existing.retry_at = 0.0
                existing.claimed = False
                self._invalidate_intermediates(old_media, include_optimized=was_finished)
                self._revision += 1
                self._condition.notify_all()

        self._notify(media_file, QueuedState())
        return True

    def remove_job(self, media_file: MediaSourceInfo) -> None:
        with self._condition:
            if self._jobs.pop(media_file.source, None) is not None:
                self._revision += 1
                self._condition.notify_all()

    def set_state(self, media_file: MediaSourceInfo, state: ProcessingState) -> None:
        with self._condition:
            job = self._jobs.get(media_file.source)
            if job is None:
                log.warning(f"Tried to update unknown job {media_file.source}")
                return
            job.state = state
            job.retry_at = 0.0
            job.claimed = False
            self._revision += 1
            self._condition.notify_all()

        self._notify(media_file, state)

    def fail_job(self, media_file: MediaSourceInfo, error_string: str) -> None:
        state = FailedState(error_string=error_string)
        with self._condition:
            job = self._jobs.get(media_file.source)
            if job is None:
                log.warning(f"Tried to fail unknown job {media_file.source}")
                return
            job.state = state
            job.retry_at = time.monotonic() + self.retry_delay_seconds
            job.claimed = False
            self._revision += 1
            self._condition.notify_all()

        self._notify(media_file, state)

    def next_media(self, timeout: float) -> MediaSourceInfo | None:
        deadline = time.monotonic() + timeout
        with self._condition:
            while True:
                now = time.monotonic()
                job = next(
                    (
                        candidate
                        for candidate in self._jobs.values()
                        if not candidate.claimed
                        and (
                            isinstance(candidate.state, QueuedState)
                            or (isinstance(candidate.state, FailedState) and candidate.retry_at <= now)
                        )
                    ),
                    None,
                )
                if job is not None:
                    job.claimed = True
                    job.processing_tries += 1
                    job.retry_at = 0.0
                    self._revision += 1
                    self._condition.notify_all()
                    return job.media

                remaining = deadline - now
                if remaining <= 0:
                    return None

                retry_waits = [
                    candidate.retry_at - now
                    for candidate in self._jobs.values()
                    if isinstance(candidate.state, FailedState) and candidate.retry_at > now
                ]
                if retry_waits:
                    remaining = min(remaining, max(min(retry_waits), 0.01))
                self._condition.wait(remaining)

    def snapshot(self) -> StatsResponseContract:
        with self._condition:
            return {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "revision": self._revision,
                "jobs": [job.to_contract() for job in self._jobs.values()],
            }
