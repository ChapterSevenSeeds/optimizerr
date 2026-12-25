from __future__ import annotations

import logging
import subprocess
from pathlib import Path

import pytest
from pydantic import TypeAdapter

import job_processor
from job_processor import HDR_FILTER, SDR_FILTER, JobProcessor
from jobs import (
    CopyLocalState,
    CopyRemoteState,
    FfmpegState,
    JobStore,
    ProcessingState,
)
from progress import ProgressCallback
from stats import StatsResponseContract
from tests.harness import AppHarness


def install_fake_media_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ffmpeg_error: Exception | None = None,
    fail_copy_on_call: int | None = None,
) -> tuple[list[tuple[Path, Path, int]], list[list[str]]]:
    copy_calls: list[tuple[Path, Path, int]] = []
    ffmpeg_calls: list[list[str]] = []

    def fake_copy(
        source: Path,
        destination: Path,
        *,
        bwlimit_kbps: int,
        on_progress: ProgressCallback,
    ) -> None:
        copy_calls.append((source, destination, bwlimit_kbps))
        if fail_copy_on_call is not None and len(copy_calls) == fail_copy_on_call:
            raise OSError("simulated copy failure")
        destination.parent.mkdir(parents=True, exist_ok=True)
        data = source.read_bytes()
        destination.write_bytes(data)
        on_progress(float(len(data)), float(len(data)), 0.0)

    def fake_ffmpeg(
        command: list[str],
        duration_seconds: float,
        on_progress: ProgressCallback,
    ) -> subprocess.CompletedProcess[str]:
        ffmpeg_calls.append(command)
        if ffmpeg_error is not None:
            raise ffmpeg_error
        output = Path(command[-1])
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"transcoded-output")
        on_progress(duration_seconds, duration_seconds, 0.0)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(job_processor, "copy_with_progress", fake_copy)
    monkeypatch.setattr(job_processor, "run_ffmpeg_with_progress", fake_ffmpeg)
    return copy_calls, ffmpeg_calls


def test_process_job_runs_pipeline_records_states_and_cleans_temp_files(
    app: AppHarness,
    video_4k_sdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Action/Movie.mkv")
    copy_calls, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    events: list[tuple[str, ProcessingState]] = []
    store = JobStore(
        notify_update=lambda _media, state: events.append((state.state, state)),
        retry_delay_seconds=60,
    )
    assert store.enqueue(media)
    processor = JobProcessor(store, max_transfer_rate_kbps=4096)
    claimed = store.next_media(timeout=0)
    assert claimed is not None

    assert processor.process_job(claimed) is True

    states = [name for name, _ in events]
    assert states[0] == "queued"
    assert states[-1] == "finished"
    assert states.index("starting") < states.index("copy_local")
    assert states.index("copy_local") < states.index("ffmpeg")
    assert states.index("ffmpeg") < states.index("copy_remote")

    copy_local_states = [state for _, state in events if isinstance(state, CopyLocalState)]
    assert copy_local_states[-1].progress_current_bytes == float(media.size_bytes)
    ffmpeg_states = [state for _, state in events if isinstance(state, FfmpegState)]
    assert ffmpeg_states[-1].progress_total_seconds == pytest.approx(media.duration_seconds)
    assert any(isinstance(state, CopyRemoteState) for _, state in events)

    assert copy_calls == [
        (media.source, media.local_copy_temp_path, 4096),
        (media.transcode_finished_path, media.optimized_pending_path, 4096),
    ]
    assert len(ffmpeg_calls) == 1
    ffmpeg_command = ffmpeg_calls[0]
    assert ffmpeg_command[ffmpeg_command.index("-vf") + 1] == SDR_FILTER
    assert ffmpeg_command[-1] == str(media.transcode_temp_path)

    snapshot = store.snapshot()
    TypeAdapter(StatsResponseContract).validate_python(snapshot)
    assert snapshot["jobs"][0]["state"] == "finished"
    assert snapshot["jobs"][0]["processing_tries"] == 1
    assert media.optimized_path.read_bytes() == b"transcoded-output"
    assert not any(path.exists() for path in media.all_temp_paths)


def test_process_job_uses_hdr_filter_for_hdr_source(
    app: AppHarness,
    video_4k_hdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_hdr, "HDR Movie.mkv")
    _, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    store = JobStore()
    store.enqueue(media)
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is True

    ffmpeg_command = ffmpeg_calls[0]
    assert ffmpeg_command[ffmpeg_command.index("-vf") + 1] == HDR_FILTER


def test_process_job_skips_non_4k_and_removes_job(
    app: AppHarness,
    video_1080p: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    media = app.add_source(video_1080p, "Short.mp4")
    store = JobStore()
    store.enqueue(media)
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    with caplog.at_level(logging.INFO):
        assert processor.process_job(claimed) is True

    assert "Skipping non-4K file" in caplog.text
    assert str(media.size_bytes) in caplog.text
    assert store.snapshot()["jobs"] == []
    assert not media.optimized_path.exists()
    assert not any(path.exists() for path in media.all_temp_paths)


def test_process_job_skips_already_optimized_and_cleans_stale_temp_files(
    app: AppHarness,
    video_4k_sdr: Path,
    video_1080p: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    media = app.add_source(video_4k_sdr, "Already Done.mkv")
    prepared = app.copy_file(video_1080p, media.optimized_path)
    expected_bytes = prepared.read_bytes()
    app.write_bytes_at(media.local_copy_path, b"stale copy")
    app.write_bytes_at(media.optimized_pending_path, b"stale pending")
    store = JobStore()
    store.enqueue(media)
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    with caplog.at_level(logging.INFO):
        assert processor.process_job(claimed) is True

    assert "Already optimized" in caplog.text
    assert store.snapshot()["jobs"] == []
    assert media.optimized_path.read_bytes() == expected_bytes
    assert not any(path.exists() for path in media.all_temp_paths)


def test_process_job_reuses_finished_transcode_and_completed_pending_copy(
    app: AppHarness,
    video_4k_sdr: Path,
    video_1080p: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Reusable.mkv")
    prepared = app.copy_file(video_1080p, media.transcode_finished_path)
    expected_bytes = prepared.read_bytes()
    copy_calls, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    store = JobStore()
    store.enqueue(media)
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is True

    assert ffmpeg_calls == []
    assert copy_calls == [(prepared, media.optimized_pending_path, 1000)]
    assert media.optimized_path.read_bytes() == expected_bytes
    assert not any(path.exists() for path in media.all_temp_paths)

    pending_media = app.add_source(video_4k_sdr, "Pending.mkv")
    pending_source = app.copy_file(video_1080p, pending_media.transcode_finished_path)
    app.copy_file(pending_source, pending_media.optimized_pending_path)
    pending_expected = pending_source.read_bytes()
    copy_calls, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    store.enqueue(pending_media)
    claimed_pending = store.next_media(timeout=0)
    assert claimed_pending is not None

    assert processor.process_job(claimed_pending) is True

    assert ffmpeg_calls == []
    assert copy_calls == []
    assert pending_media.optimized_path.read_bytes() == pending_expected
    assert not pending_media.transcode_finished_path.exists()
    assert not any(path.exists() for path in pending_media.all_temp_paths)


def test_process_job_records_failure_and_cleans_local_copy(
    app: AppHarness,
    video_4k_sdr: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    media = app.add_source(video_4k_sdr, "Failing.mkv")
    install_fake_media_tools(monkeypatch, ffmpeg_error=RuntimeError("ffmpeg exploded"))
    store = JobStore(retry_delay_seconds=60)
    store.enqueue(media)
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    with caplog.at_level(logging.ERROR):
        assert processor.process_job(claimed) is False

    assert "Failed to optimize" in caplog.text
    snapshot = store.snapshot()
    assert snapshot["jobs"][0]["state"] == "failed"
    assert snapshot["jobs"][0]["error_string"] == "ffmpeg exploded"
    assert not media.local_copy_path.exists()
    assert not media.local_copy_temp_path.exists()
    assert not media.transcode_temp_path.exists()
    assert not media.transcode_finished_path.exists()
    assert not media.optimized_pending_path.exists()
    assert not media.optimized_path.exists()


def test_process_job_keeps_finished_transcode_for_retry_after_publish_failure(
    app: AppHarness,
    video_4k_sdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Retryable.mkv")
    install_fake_media_tools(monkeypatch, fail_copy_on_call=2)
    store = JobStore(retry_delay_seconds=0.0)
    store.enqueue(media)
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is False

    failed_snapshot = store.snapshot()
    assert failed_snapshot["jobs"][0]["state"] == "failed"
    assert failed_snapshot["jobs"][0]["error_string"] == "simulated copy failure"
    assert media.transcode_finished_path.read_bytes() == b"transcoded-output"
    assert not media.local_copy_path.exists()
    assert not media.local_copy_temp_path.exists()
    assert not media.transcode_temp_path.exists()
    assert not media.optimized_pending_path.exists()
    assert not media.optimized_path.exists()

    install_fake_media_tools(monkeypatch)
    retry_media = store.next_media(timeout=1.0)
    assert retry_media is not None

    assert processor.process_job(retry_media) is True

    finished_snapshot = store.snapshot()
    assert finished_snapshot["jobs"][0]["state"] == "finished"
    assert finished_snapshot["jobs"][0]["processing_tries"] == 2
    assert media.optimized_path.read_bytes() == b"transcoded-output"
    assert not media.transcode_finished_path.exists()
    assert not any(path.exists() for path in media.all_temp_paths)
