from __future__ import annotations

import random

import pytest
from pydantic import TypeAdapter

from frontend.mock_server import MockStatsStore, parse_args
from stats import StatsResponseContract


class FakeClock:
    def __init__(self, now: float = 100.0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_mock_store_starts_with_initial_jobs_and_adds_new_jobs_on_interval() -> None:
    clock = FakeClock()
    store = MockStatsStore(
        initial_jobs=1,
        new_job_interval=10.0,
        min_step_seconds=100.0,
        max_step_seconds=100.0,
        random_source=random.Random(1),
        clock=clock,
    )

    first = TypeAdapter(StatsResponseContract).validate_python(store.snapshot())
    assert len(first["jobs"]) == 1
    assert first["jobs"][0]["display_name"] == "Mock Movie 1.mkv"
    assert first["jobs"][0]["state"] == "copy_local"

    clock.advance(9.0)
    assert len(store.snapshot()["jobs"]) == 1

    clock.advance(2.0)
    second = TypeAdapter(StatsResponseContract).validate_python(store.snapshot())
    assert [job["display_name"] for job in second["jobs"]] == ["Mock Movie 1.mkv", "Mock Movie 2.mkv"]
    assert second["jobs"][1]["state"] == "queued"
    assert second["jobs"][1]["source_path"] != second["jobs"][0]["source_path"]


def test_mock_store_advances_through_processing_steps_with_random_durations() -> None:
    clock = FakeClock()
    store = MockStatsStore(
        initial_jobs=1,
        new_job_interval=1000.0,
        min_step_seconds=2.0,
        max_step_seconds=4.0,
        random_source=random.Random(7),
        clock=clock,
    )

    copy_local = store.snapshot()["jobs"][0]
    assert copy_local["state"] == "copy_local"
    assert copy_local["progress"]["unit"] == "bytes"
    copy_local_eta = copy_local["progress"]["eta_seconds"]
    assert copy_local_eta is not None
    assert 2.0 <= copy_local_eta <= 4.0

    clock.advance(copy_local_eta + 0.05)
    ffmpeg = store.snapshot()["jobs"][0]
    assert ffmpeg["state"] == "ffmpeg"
    assert ffmpeg["progress"]["unit"] == "seconds"

    clock.advance(4.1)
    copy_remote = store.snapshot()["jobs"][0]
    assert copy_remote["state"] == "copy_remote"
    assert copy_remote["progress"]["unit"] == "bytes"

    copy_remote_eta = copy_remote["progress"]["eta_seconds"]
    assert copy_remote_eta is not None
    clock.advance(copy_remote_eta + 0.05)
    finished = store.snapshot()["jobs"][0]
    assert finished["state"] == "finished"


def test_mock_store_validates_configuration() -> None:
    with pytest.raises(ValueError, match="initial_jobs"):
        MockStatsStore(initial_jobs=-1, new_job_interval=10.0, min_step_seconds=1.0, max_step_seconds=2.0)
    with pytest.raises(ValueError, match="new_job_interval"):
        MockStatsStore(initial_jobs=0, new_job_interval=0.0, min_step_seconds=1.0, max_step_seconds=2.0)
    with pytest.raises(ValueError, match="min_step_seconds"):
        MockStatsStore(initial_jobs=0, new_job_interval=10.0, min_step_seconds=-1.0, max_step_seconds=2.0)
    with pytest.raises(ValueError, match="max_step_seconds"):
        MockStatsStore(initial_jobs=0, new_job_interval=10.0, min_step_seconds=3.0, max_step_seconds=2.0)


def test_mock_server_cli_args() -> None:
    defaults = parse_args([])
    assert defaults.host == "127.0.0.1"
    assert defaults.port == 8000
    assert defaults.initial_jobs == 5
    assert defaults.new_job_interval == 30.0
    assert defaults.min_step_seconds == 2.0
    assert defaults.max_step_seconds == 8.0

    custom = parse_args(
        [
            "--host",
            "0.0.0.0",
            "--port",
            "9000",
            "--initial-jobs",
            "3",
            "--new-job-interval",
            "5.5",
            "--min-step-seconds",
            "1",
            "--max-step-seconds",
            "2.5",
        ]
    )
    assert custom.host == "0.0.0.0"
    assert custom.port == 9000
    assert custom.initial_jobs == 3
    assert custom.new_job_interval == 5.5
    assert custom.min_step_seconds == 1.0
    assert custom.max_step_seconds == 2.5
