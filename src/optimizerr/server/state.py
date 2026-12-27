from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from optimizerr.shared.models import ProgressContract, WorkerStatusResponse


@dataclass(frozen=True)
class FileStat:
    size: int
    mtime_ns: int


@dataclass
class WorkerRuntime:
    id: int
    name: str
    url: str
    api_key: str
    enabled: bool
    online: bool = False
    last_ok: float | None = None
    created_mono: float = field(default_factory=time.monotonic)
    last_seen_at: datetime | None = None
    status: WorkerStatusResponse | None = None
    last_error: str | None = None
    protocol_ok: bool | None = None
    cooldown_until: float = 0.0
    updating: bool = False
    generation: int = 0


@dataclass
class AttemptRuntime:
    attempt_id: str
    job_id: int
    worker_id: int
    task: asyncio.Task[None] | None = None
    downloaded: bool = False


@dataclass(frozen=True)
class CompleteResult:
    """What JobRunner should do after JobManager.complete() returns."""

    kind: Literal["done", "wait", "redownload", "retry_publish"]
    message: str | None = None


DONE = CompleteResult("done")
WAIT = CompleteResult("wait")


@dataclass(frozen=True)
class AttemptInfo:
    attempt_id: str
    job_id: int
    file_id: int
    worker_id: int
    source_path: Path
    output_path: Path
    source_size_bytes: int
    source_mtime_ns: int
    duration_seconds: float
    is_hdr: bool
    source_name: str


class AttemptRequeue(Exception):
    """The attempt should be released and retried without counting a failure."""

    def __init__(self, reason: str, *, avoid_worker_id: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.avoid_worker_id = avoid_worker_id


class WorkerJobFailed(Exception):
    """A real job failure that counts against the retry budget."""


class SourceChangedDuringJob(Exception):
    pass


class SourceMissingDuringJob(Exception):
    pass


class SourceCheckUnavailable(Exception):
    """The source could not be checked right now (e.g. an unavailable library)."""


class OutputConflict(Exception):
    """The target output path cannot be safely written."""


class RuntimeState:
    """Mutable in-memory state shared by the server's collaborating services."""

    def __init__(self) -> None:
        self.workers: dict[int, WorkerRuntime] = {}
        self.active_attempts: dict[str, AttemptRuntime] = {}
        self.progress: dict[int, ProgressContract | None] = {}
        self.state_lock = asyncio.Lock()
        # Serializes source uploads so bandwidth is not split across workers
        # before the first worker can start transcoding. The lock is released
        # temporarily if a worker connection fails so other jobs are not blocked.
        self.upload_lock = asyncio.Lock()
        self.stopping = False
