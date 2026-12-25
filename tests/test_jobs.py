from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import TypeAdapter

from jobs import (
    CopyLocalState,
    CopyRemoteState,
    FailedState,
    FfmpegState,
    FinishedState,
    Job,
    JobStore,
    ProcessingState,
    QueuedState,
    StartingState,
    progress_contract,
)
from media import MediaSourceInfo
from stats import StatsResponseContract
from tests.harness import AppHarness


def make_media(app: AppHarness, name: str = "Movie.mkv", content: bytes = b"content") -> MediaSourceInfo:
    source = app.write_bytes_at(app.library / name, content)
    return MediaSourceInfo(library=app.library, source=source)


def test_progress_contract_rounds_values_and_handles_missing_eta() -> None:
    assert progress_contract("seconds", 30.0, 120.0, 15.0) == {
        "unit": "seconds",
        "processed": 30.0,
        "total": 120.0,
        "percent": 25.0,
        "eta_seconds": 15.0,
    }
    assert progress_contract("bytes", 150.0, 100.0, -5.0) == {
        "unit": "bytes",
        "processed": 150.0,
        "total": 100.0,
        "percent": 100.0,
        "eta_seconds": 0.0,
    }
    assert progress_contract("bytes", 10.0, 0.0, None) == {
        "unit": "bytes",
        "processed": 10.0,
        "total": 0.0,
        "percent": None,
        "eta_seconds": None,
    }


@pytest.mark.parametrize(
    ("state", "expected_extra"),
    [
        (QueuedState(), {}),
        (StartingState(), {}),
        (
            CopyLocalState(50.0, 100.0, 5.0),
            {"progress": {"unit": "bytes", "processed": 50.0, "total": 100.0, "percent": 50.0, "eta_seconds": 5.0}},
        ),
        (
            FfmpegState(30.0, 120.0, 15.0),
            {"progress": {"unit": "seconds", "processed": 30.0, "total": 120.0, "percent": 25.0, "eta_seconds": 15.0}},
        ),
        (
            CopyRemoteState(25.0, 100.0, None),
            {"progress": {"unit": "bytes", "processed": 25.0, "total": 100.0, "percent": 25.0, "eta_seconds": None}},
        ),
        (FinishedState(), {}),
        (FailedState(error_string="disk full"), {"error_string": "disk full"}),
    ],
)
def test_job_to_contract_serializes_discriminated_states(
    app: AppHarness,
    state: ProcessingState,
    expected_extra: dict[str, object],
) -> None:
    media = make_media(app, "Movie.mkv", b"12345")
    job = Job(media=media, size_bytes=123, state=state, processing_tries=2)

    contract = job.to_contract()

    expected: dict[str, object] = {
        "source_path": str(media.source),
        "display_name": "Movie.mkv",
        "size_bytes": 123,
        "processing_tries": 2,
        "state": state.state,
        **expected_extra,
    }
    assert contract == expected
    snapshot: StatsResponseContract = {
        "generated_at": "2026-01-01T00:00:00+00:00",
        "revision": 1,
        "jobs": [contract],
    }
    TypeAdapter(StatsResponseContract).validate_python(snapshot)


def test_store_enqueues_dedupes_and_notifies(app: AppHarness) -> None:
    first = make_media(app, "First.mkv")
    second = make_media(app, "Second.mkv", b"other")
    events: list[tuple[str, str]] = []
    store = JobStore(notify_update=lambda media, state: events.append((media.source.name, state.state)))

    assert store.enqueue(first) is True
    assert store.enqueue(first) is False
    assert store.enqueue(second) is True

    snapshot = store.snapshot()
    assert snapshot["revision"] == 2
    assert [job["source_path"] for job in snapshot["jobs"]] == [str(first.source), str(second.source)]
    assert [job["state"] for job in snapshot["jobs"]] == ["queued", "queued"]
    assert events == [("First.mkv", "queued"), ("Second.mkv", "queued")]
    TypeAdapter(StatsResponseContract).validate_python(snapshot)


def test_store_updates_states_and_removes_jobs(app: AppHarness) -> None:
    media = make_media(app, "Movie.mkv", b"12345")
    events: list[str] = []
    store = JobStore(notify_update=lambda _media, state: events.append(state.state))
    store.enqueue(media)

    store.set_state(media, CopyLocalState(25.0, 100.0, 5.0))
    snapshot = store.snapshot()
    job = snapshot["jobs"][0]
    assert job["state"] == "copy_local"
    assert job["progress"] == {
        "unit": "bytes",
        "processed": 25.0,
        "total": 100.0,
        "percent": 25.0,
        "eta_seconds": 5.0,
    }
    assert events == ["queued", "copy_local"]

    store.remove_job(media)
    assert store.snapshot()["jobs"] == []


def test_store_isolates_notification_callback_errors(app: AppHarness) -> None:
    media = make_media(app, "Movie.mkv")

    def broken_callback(_media: MediaSourceInfo, _state: ProcessingState) -> None:
        raise RuntimeError("listener failed")

    store = JobStore(notify_update=broken_callback)
    assert store.enqueue(media) is True
    store.set_state(media, StartingState())
    assert store.snapshot()["jobs"][0]["state"] == "starting"


def test_store_next_media_claims_queued_jobs_in_order(app: AppHarness) -> None:
    first = make_media(app, "First.mkv")
    second = make_media(app, "Second.mkv")
    store = JobStore()
    store.enqueue(first)
    store.enqueue(second)

    claimed_first = store.next_media(timeout=0)
    claimed_second = store.next_media(timeout=0)
    assert claimed_first is first
    assert claimed_second is second
    assert store.next_media(timeout=0) is None

    snapshot = store.snapshot()
    assert [job["processing_tries"] for job in snapshot["jobs"]] == [1, 1]


def test_store_retries_failed_jobs_after_delay(app: AppHarness) -> None:
    media = make_media(app, "Movie.mkv")
    store = JobStore(retry_delay_seconds=0.05)
    store.enqueue(media)

    claimed = store.next_media(timeout=0)
    assert claimed is media
    store.fail_job(media, "copy failed")

    snapshot = store.snapshot()
    assert snapshot["jobs"][0]["state"] == "failed"
    assert snapshot["jobs"][0]["error_string"] == "copy failed"

    # Not available immediately, but becomes available after the retry delay.
    assert store.next_media(timeout=0) is None
    retried = store.next_media(timeout=1.0)
    assert retried is media
    assert store.snapshot()["jobs"][0]["processing_tries"] == 2
