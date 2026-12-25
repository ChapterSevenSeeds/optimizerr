from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import TypedDict


class JobState(StrEnum):
    COPY_LOCAL = "copy_local"
    FFMPEG = "ffmpeg"
    COPY_REMOTE = "copy_remote"


class ProgressUnit(StrEnum):
    BYTES = "bytes"
    SECONDS = "seconds"


class QueueItemContract(TypedDict):
    source_path: str
    display_name: str
    size_bytes: int


class ProgressContract(TypedDict):
    unit: ProgressUnit
    processed: float
    total: float
    percent: float | None
    eta_seconds: float | None


class CurrentJobContract(TypedDict):
    source_path: str
    display_name: str
    size_bytes: int
    state: JobState
    progress: ProgressContract | None


class StatsResponseContract(TypedDict):
    generated_at: str
    queue: list[QueueItemContract]
    current: CurrentJobContract | None


@dataclass(frozen=True)
class _QueuedJob:
    source_path: str
    display_name: str
    size_bytes: int

    def to_contract(self) -> QueueItemContract:
        return {
            "source_path": self.source_path,
            "display_name": self.display_name,
            "size_bytes": self.size_bytes,
        }


@dataclass
class _ProgressState:
    unit: ProgressUnit
    processed: float
    total: float
    eta_seconds: float | None

    def to_contract(self) -> ProgressContract:
        percent: float | None = None
        if self.total > 0:
            raw_percent = max(0.0, min(100.0, self.processed / self.total * 100.0))
            percent = round(raw_percent, 2) if math.isfinite(raw_percent) else None

        eta_seconds: float | None = None
        if self.eta_seconds is not None and math.isfinite(self.eta_seconds):
            eta_seconds = round(max(0.0, self.eta_seconds), 2)

        return {
            "unit": self.unit,
            "processed": round(self.processed, 2),
            "total": round(self.total, 2),
            "percent": percent,
            "eta_seconds": eta_seconds,
        }


@dataclass
class _CurrentJob:
    source_path: str
    display_name: str
    size_bytes: int
    state: JobState
    progress: _ProgressState | None = None

    def to_contract(self) -> CurrentJobContract:
        return {
            "source_path": self.source_path,
            "display_name": self.display_name,
            "size_bytes": self.size_bytes,
            "state": self.state,
            "progress": self.progress.to_contract() if self.progress is not None else None,
        }


class StatsTracker:
    """Thread-safe in-memory state exposed by the stats HTTP API."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queue: list[_QueuedJob] = []
        self._current: _CurrentJob | None = None

    def enqueue(self, source_path: Path, size_bytes: int) -> bool:
        target = str(source_path)
        queued_job = _QueuedJob(
            source_path=target,
            display_name=source_path.name,
            size_bytes=size_bytes,
        )
        with self._lock:
            if any(job.source_path == target for job in self._queue):
                return False
            if self._current is not None and self._current.source_path == target:
                return False
            self._queue.append(queued_job)
            return True

    def remove_from_queue(self, source_path: Path) -> None:
        target = str(source_path)
        with self._lock:
            for index, queued_job in enumerate(self._queue):
                if queued_job.source_path == target:
                    del self._queue[index]
                    break

    def start_job(self, source_path: Path, size_bytes: int, state: JobState = JobState.COPY_LOCAL) -> None:
        current = _CurrentJob(
            source_path=str(source_path),
            display_name=source_path.name,
            size_bytes=size_bytes,
            state=state,
        )
        with self._lock:
            self._current = current

    def set_state(self, state: JobState) -> None:
        with self._lock:
            if self._current is not None:
                self._current.state = state
                self._current.progress = None

    def update_progress(
        self,
        unit: ProgressUnit,
        processed: float,
        total: float,
        eta_seconds: float | None,
    ) -> None:
        with self._lock:
            if self._current is None:
                return
            self._current.progress = _ProgressState(
                unit=unit,
                processed=processed,
                total=total,
                eta_seconds=eta_seconds,
            )

    def finish_current(self) -> None:
        with self._lock:
            self._current = None

    def snapshot(self) -> StatsResponseContract:
        with self._lock:
            return {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "queue": [queued_job.to_contract() for queued_job in self._queue],
                "current": self._current.to_contract() if self._current is not None else None,
            }
