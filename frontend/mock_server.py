#!/usr/bin/env python3
"""Serve the built frontend with a simulated /api/stats backend."""

from __future__ import annotations

import argparse
import random
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from http_stats import start_stats_server
from stats import (
    CopyLocalJobContract,
    CopyRemoteJobContract,
    FfmpegJobContract,
    FinishedJobContract,
    JobBaseContract,
    JobContract,
    ProgressContract,
    ProgressUnit,
    QueuedJobContract,
    StatsResponseContract,
)

FRONTEND_DIR = Path(__file__).resolve().parent
STATIC_DIR = FRONTEND_DIR / "dist"

type MockJobState = Literal["queued", "copy_local", "ffmpeg", "copy_remote", "finished"]


@dataclass
class MockJob:
    source_path: str
    display_name: str
    size_bytes: int
    duration_seconds: float
    state: MockJobState = "queued"
    state_started_at: float = 0.0
    state_duration_seconds: float = 0.0
    processing_tries: int = 0


class MockStatsStore:
    """Thread-safe simulated job store that advances based on wall-clock time."""

    def __init__(
        self,
        *,
        initial_jobs: int,
        new_job_interval: float,
        min_step_seconds: float,
        max_step_seconds: float,
        random_source: random.Random | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if initial_jobs < 0:
            raise ValueError("initial_jobs must be non-negative")
        if new_job_interval <= 0:
            raise ValueError("new_job_interval must be positive")
        if min_step_seconds < 0:
            raise ValueError("min_step_seconds must be non-negative")
        if max_step_seconds < min_step_seconds:
            raise ValueError("max_step_seconds must be greater than or equal to min_step_seconds")

        self._lock = threading.Lock()
        self._random = random_source or random.Random()
        self._clock = clock
        self._new_job_interval = new_job_interval
        self._min_step_seconds = min_step_seconds
        self._max_step_seconds = max_step_seconds
        self._jobs: list[MockJob] = []
        self._active_job: MockJob | None = None
        self._next_job_number = 1
        self._revision = 0
        self._started_at = clock()
        self._next_job_at = self._started_at + new_job_interval

        for _ in range(initial_jobs):
            self._add_job_locked()
        self._advance_locked(self._started_at)

    def _add_job_locked(self) -> None:
        index = self._next_job_number
        self._next_job_number += 1
        title = f"Mock Movie {index}"
        display_name = f"{title}.mkv"
        source_path = f"/media/movies/{title} ({2000 + index % 26})/{display_name}"
        self._jobs.append(
            MockJob(
                source_path=source_path,
                display_name=display_name,
                size_bytes=self._random.randint(2, 12) * 1024**3,
                duration_seconds=float(self._random.randint(3600, 9000)),
            )
        )
        self._revision += 1

    def _new_step_duration_locked(self) -> float:
        return self._random.uniform(self._min_step_seconds, self._max_step_seconds)

    def _advance_locked(self, now: float) -> None:
        if now >= self._next_job_at:
            self._add_job_locked()
            self._next_job_at = now + self._new_job_interval

        cursor = now
        while True:
            if self._active_job is None:
                self._active_job = next((job for job in self._jobs if job.state == "queued"), None)
                if self._active_job is None:
                    break
                self._active_job.processing_tries = 1
                self._active_job.state = "copy_local"
                self._active_job.state_started_at = cursor
                self._active_job.state_duration_seconds = self._new_step_duration_locked()
                self._revision += 1

            job = self._active_job
            step_end = job.state_started_at + job.state_duration_seconds
            if step_end > now:
                break

            cursor = step_end
            if job.state == "copy_local":
                job.state = "ffmpeg"
                job.state_started_at = cursor
                job.state_duration_seconds = self._new_step_duration_locked()
            elif job.state == "ffmpeg":
                job.state = "copy_remote"
                job.state_started_at = cursor
                job.state_duration_seconds = self._new_step_duration_locked()
            else:
                job.state = "finished"
                job.state_started_at = 0.0
                job.state_duration_seconds = 0.0
                self._active_job = None
            self._revision += 1

    @staticmethod
    def _progress(unit: ProgressUnit, processed: float, total: float, remaining: float) -> ProgressContract:
        percent = round(max(0.0, min(100.0, processed / total * 100.0)), 2) if total > 0 else None
        return {
            "unit": unit,
            "processed": round(processed, 2),
            "total": round(total, 2),
            "percent": percent,
            "eta_seconds": round(max(0.0, remaining), 2),
        }

    def _job_contract_locked(self, job: MockJob, now: float) -> JobContract:
        base: JobBaseContract = {
            "source_path": job.source_path,
            "display_name": job.display_name,
            "size_bytes": job.size_bytes,
            "processing_tries": job.processing_tries,
        }
        if job.state == "queued":
            queued: QueuedJobContract = {**base, "state": "queued"}
            return queued
        if job.state == "finished":
            finished: FinishedJobContract = {**base, "state": "finished"}
            return finished

        elapsed = max(0.0, min(now - job.state_started_at, job.state_duration_seconds))
        fraction = elapsed / job.state_duration_seconds if job.state_duration_seconds > 0 else 1.0
        remaining = max(0.0, job.state_duration_seconds - elapsed)

        if job.state == "copy_local":
            copy_local: CopyLocalJobContract = {
                **base,
                "state": "copy_local",
                "progress": self._progress("bytes", job.size_bytes * fraction, float(job.size_bytes), remaining),
            }
            return copy_local
        if job.state == "ffmpeg":
            ffmpeg: FfmpegJobContract = {
                **base,
                "state": "ffmpeg",
                "progress": self._progress(
                    "seconds",
                    job.duration_seconds * fraction,
                    job.duration_seconds,
                    remaining,
                ),
            }
            return ffmpeg
        copy_remote: CopyRemoteJobContract = {
            **base,
            "state": "copy_remote",
            "progress": self._progress("bytes", job.size_bytes * fraction, float(job.size_bytes), remaining),
        }
        return copy_remote

    def snapshot(self) -> StatsResponseContract:
        with self._lock:
            now = self._clock()
            self._advance_locked(now)
            return {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "revision": self._revision,
                "jobs": [self._job_contract_locked(job, now) for job in self._jobs],
            }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the built Optimizerr frontend with a simulated backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--initial-jobs",
        type=int,
        default=5,
        help="Number of fake jobs present when the server starts (default: 5)",
    )
    parser.add_argument(
        "--new-job-interval",
        type=float,
        default=30.0,
        metavar="SECONDS",
        help="Seconds between newly added fake jobs (default: 30)",
    )
    parser.add_argument(
        "--min-step-seconds",
        type=float,
        default=2.0,
        metavar="SECONDS",
        help="Minimum random duration for each processing step (default: 2)",
    )
    parser.add_argument(
        "--max-step-seconds",
        type=float,
        default=8.0,
        metavar="SECONDS",
        help="Maximum random duration for each processing step (default: 8)",
    )
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    try:
        store = MockStatsStore(
            initial_jobs=args.initial_jobs,
            new_job_interval=args.new_job_interval,
            min_step_seconds=args.min_step_seconds,
            max_step_seconds=args.max_step_seconds,
        )
    except ValueError as e:
        raise SystemExit(str(e)) from e

    if not (STATIC_DIR / "index.html").is_file():
        raise SystemExit("frontend/dist is missing; run `npm run build` in frontend/ first")

    server = start_stats_server(args.host, args.port, store, STATIC_DIR)
    print(f"Mock stats UI available at http://{args.host}:{server.port}", flush=True)
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()


if __name__ == "__main__":
    main()
