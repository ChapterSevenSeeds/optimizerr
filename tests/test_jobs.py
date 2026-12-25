from __future__ import annotations

import os
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from jobs import (
    CopyLocalState,
    CopyRemoteState,
    EnqueueOutcome,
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
from tests.harness import AppHarness, make_source_info


def make_media(app: AppHarness, name: str = "Movie.mkv", content: bytes = b"content") -> MediaSourceInfo:
    source = app.write_bytes_at(app.library / name, content)
    return make_source_info(app.library, source)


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
    stat = media.source.stat()
    job = Job(
        media=media,
        source_mtime_ns=stat.st_mtime_ns,
        state=state,
        processing_tries=2,
    )

    contract = job.to_contract()

    expected: dict[str, object] = {
        "source_path": str(media.source),
        "display_name": "Movie.mkv",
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

    assert store.enqueue(first) is EnqueueOutcome.ENQUEUED
    assert store.enqueue(first) is EnqueueOutcome.ALREADY_KNOWN
    assert store.enqueue(second) is EnqueueOutcome.ENQUEUED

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
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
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


def test_store_refreshes_queued_job_when_source_changes(app: AppHarness) -> None:
    old_media = make_media(app, "Movie.mkv", b"old")
    store = JobStore()
    assert store.enqueue(old_media)
    stale_transcode = app.write_bytes_at(old_media.transcode_finished_path, b"old transcode")

    new_source = app.write_bytes_at(app.library / "Movie.mkv", b"new content longer")
    new_media = make_source_info(app.library, new_source)

    assert store.enqueue(new_media) is EnqueueOutcome.ENQUEUED
    job = store.snapshot()["jobs"][0]
    assert job["state"] == "queued"
    assert not stale_transcode.exists()
    assert store.next_media(timeout=0) is new_media


def test_store_refreshes_failed_job_and_discards_old_transcode(app: AppHarness) -> None:
    old_media = make_media(app, "Movie.mkv", b"old")
    store = JobStore()
    store.enqueue(old_media)
    claimed = store.next_media(timeout=0)
    assert claimed is old_media
    store.fail_job(old_media, "boom")
    assert store.snapshot()["jobs"][0]["state"] == "failed"
    stale_transcode = app.write_bytes_at(old_media.transcode_finished_path, b"old transcode")

    new_source = app.write_bytes_at(app.library / "Movie.mkv", b"new content longer")
    new_media = make_source_info(app.library, new_source)

    assert store.enqueue(new_media) is EnqueueOutcome.ENQUEUED
    job = store.snapshot()["jobs"][0]
    assert job["state"] == "queued"
    assert not stale_transcode.exists()
    assert store.next_media(timeout=0) is new_media


def test_store_defers_changed_source_during_active_work_until_next_scan(app: AppHarness) -> None:
    old_media = make_media(app, "Movie.mkv", b"old")
    store = JobStore()
    store.enqueue(old_media)
    claimed = store.next_media(timeout=0)
    assert claimed is old_media
    store.set_state(old_media, StartingState())
    local_copy = app.write_bytes_at(old_media.local_copy_path, b"old local")
    old_output = app.write_bytes_at(old_media.optimized_path, b"old output")

    new_source = app.write_bytes_at(app.library / "Movie.mkv", b"new content longer")
    new_media = make_source_info(app.library, new_source)

    assert store.enqueue(new_media) is EnqueueOutcome.BUSY
    active_job = store.snapshot()["jobs"][0]
    assert active_job["state"] == "starting"
    assert local_copy.exists()
    assert old_output.exists()

    store.set_state(old_media, FinishedState())

    # The next scan re-emits the changed source, which refreshes the finished job.
    assert store.enqueue(new_media) is EnqueueOutcome.ENQUEUED
    queued_job = store.snapshot()["jobs"][0]
    assert queued_job["state"] == "queued"
    assert not local_copy.exists()
    assert not old_output.exists()
    assert store.next_media(timeout=0) is new_media


def test_store_refreshes_failed_source_on_next_scan_after_active_failure(app: AppHarness) -> None:
    old_media = make_media(app, "Movie.mkv", b"old")
    store = JobStore()
    store.enqueue(old_media)
    claimed = store.next_media(timeout=0)
    assert claimed is old_media
    store.set_state(old_media, StartingState())
    stale_transcode = app.write_bytes_at(old_media.transcode_finished_path, b"old transcode")

    new_source = app.write_bytes_at(app.library / "Movie.mkv", b"new content longer")
    new_media = make_source_info(app.library, new_source)
    assert store.enqueue(new_media) is EnqueueOutcome.BUSY

    store.fail_job(old_media, "old version failed")
    assert store.enqueue(new_media) is EnqueueOutcome.ENQUEUED
    job = store.snapshot()["jobs"][0]
    assert job["state"] == "queued"
    assert not stale_transcode.exists()
    assert store.next_media(timeout=0) is new_media


def test_store_propagates_invalidation_failures_without_committing_replacement(app: AppHarness) -> None:
    old_media = make_media(app, "Movie.mkv", b"old")
    store = JobStore()
    assert store.enqueue(old_media) is EnqueueOutcome.ENQUEUED
    old_media.local_copy_path.mkdir(parents=True)

    new_source = app.write_bytes_at(app.library / "Movie.mkv", b"new content longer")
    new_media = make_source_info(app.library, new_source)

    with pytest.raises(OSError):
        store.enqueue(new_media)

    job = store.snapshot()["jobs"][0]
    assert job["state"] == "queued"
    assert store.next_media(timeout=0) is old_media


def test_store_dedupes_by_source_path_and_mtime(app: AppHarness) -> None:
    media = make_media(app, "Movie.mkv", b"first")
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    original_stat = media.source.stat()

    app.write_bytes_at(media.source, b"different size")
    os.utime(media.source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert store.enqueue(media) is EnqueueOutcome.ALREADY_KNOWN

    os.utime(media.source, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 1_000_000))
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
