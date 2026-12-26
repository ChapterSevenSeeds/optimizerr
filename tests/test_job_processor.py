from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import TypeAdapter

import job_processor
from job_processor import HDR_FILTER, SDR_FILTER, JobProcessor
from jobs import (
    CopyLocalState,
    CopyRemoteState,
    EnqueueOutcome,
    FfmpegState,
    JobStore,
    ProcessingState,
)
from media import MediaProbeInfo, probe_media_file
from progress import ProgressCallback
from stats import StatsResponseContract
from tests.harness import AppHarness, ensure_newer


def force_new_mtime(path: Path, old_mtime_ns: int) -> None:
    stat = path.stat()
    if stat.st_mtime_ns == old_mtime_ns:
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))


def install_fake_media_tools(
    monkeypatch: pytest.MonkeyPatch,
    *,
    ffmpeg_error: Exception | None = None,
    fail_copy_on_call: int | None = None,
    after_copy: Callable[[Path, Path], None] | None = None,
    after_ffmpeg: Callable[[], None] | None = None,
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
        if after_copy is not None:
            after_copy(source, destination)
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
        if after_ffmpeg is not None:
            after_ffmpeg()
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
    probe = probe_media_file(media.source)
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
    assert copy_local_states[-1].progress_current_bytes == float(media.source.stat().st_size)
    ffmpeg_states = [state for _, state in events if isinstance(state, FfmpegState)]
    assert ffmpeg_states[-1].progress_total_seconds == pytest.approx(probe.duration_seconds)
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
    assert str(media.source.stat().st_size) in caplog.text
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
    ensure_newer(prepared, media.source)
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


def test_process_job_reprobes_source_changed_while_queued(
    app: AppHarness,
    video_4k_hdr: Path,
    video_4k_sdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_hdr, "HDR Movie.mkv")
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    assert claimed is media

    old_mtime_ns = media.source.stat().st_mtime_ns
    app.copy_file(video_4k_sdr, media.source)
    force_new_mtime(media.source, old_mtime_ns)
    _, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is True

    ffmpeg_command = ffmpeg_calls[0]
    assert ffmpeg_command[ffmpeg_command.index("-vf") + 1] == SDR_FILTER
    job = store.snapshot()["jobs"][0]
    assert job["state"] == "finished"


def test_process_job_requeues_source_changed_during_local_copy(
    app: AppHarness,
    video_4k_sdr: Path,
    video_4k_hdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Changing.mkv")
    changed = False

    def replace_source(source: Path, _destination: Path) -> None:
        nonlocal changed
        if source == media.source and not changed:
            changed = True
            old_mtime_ns = media.source.stat().st_mtime_ns
            app.copy_file(video_4k_hdr, media.source)
            force_new_mtime(media.source, old_mtime_ns)

    _, ffmpeg_calls = install_fake_media_tools(monkeypatch, after_copy=replace_source)
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    assert claimed is media
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is False

    assert ffmpeg_calls == []
    job = store.snapshot()["jobs"][0]
    assert job["state"] == "queued"
    assert not media.optimized_path.exists()
    assert not any(path.exists() for path in media.all_temp_paths)
    requeued = store.next_media(timeout=0)
    assert requeued is not None
    assert processor.process_job(requeued) is True
    assert len(ffmpeg_calls) == 1
    ffmpeg_command = ffmpeg_calls[0]
    assert ffmpeg_command[ffmpeg_command.index("-vf") + 1] == HDR_FILTER


def test_process_job_requeues_source_changed_before_publish(
    app: AppHarness,
    video_4k_sdr: Path,
    video_4k_hdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Publishing.mkv")
    changed = False

    def replace_source() -> None:
        nonlocal changed
        if not changed:
            changed = True
            old_mtime_ns = media.source.stat().st_mtime_ns
            app.copy_file(video_4k_hdr, media.source)
            force_new_mtime(media.source, old_mtime_ns)

    _, ffmpeg_calls = install_fake_media_tools(monkeypatch, after_ffmpeg=replace_source)
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    assert claimed is media
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is False

    assert len(ffmpeg_calls) == 1
    job = store.snapshot()["jobs"][0]
    assert job["state"] == "queued"
    assert not media.optimized_path.exists()
    assert not any(path.exists() for path in media.all_temp_paths)
    requeued = store.next_media(timeout=0)
    assert requeued is not None
    assert processor.process_job(requeued) is True
    assert len(ffmpeg_calls) == 2
    second_command = ffmpeg_calls[1]
    assert second_command[second_command.index("-vf") + 1] == HDR_FILTER


def test_process_job_requeues_source_changed_during_remote_copy(
    app: AppHarness,
    video_4k_sdr: Path,
    video_4k_hdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Remote Race.mkv")
    changed = False

    def replace_source(source: Path, _destination: Path) -> None:
        nonlocal changed
        if source == media.transcode_finished_path and not changed:
            changed = True
            old_mtime_ns = media.source.stat().st_mtime_ns
            app.copy_file(video_4k_hdr, media.source)
            force_new_mtime(media.source, old_mtime_ns)

    install_fake_media_tools(monkeypatch, after_copy=replace_source)
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    assert claimed is media
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is False

    job = store.snapshot()["jobs"][0]
    assert job["state"] == "queued"
    assert not media.optimized_path.exists()
    assert not any(path.exists() for path in media.all_temp_paths)
    requeued = store.next_media(timeout=0)
    assert requeued is not None
    assert requeued.source == media.source


def test_process_job_reprobes_failed_probe_metadata_on_retry(
    app: AppHarness,
    video_4k_sdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Probe Retry.mkv")
    real_probe = job_processor.probe_media_file
    probe_calls = 0

    def flaky_probe(source: Path) -> MediaProbeInfo:
        nonlocal probe_calls
        probe_calls += 1
        if probe_calls == 1:
            raise RuntimeError("transient ffprobe failure")
        return real_probe(source)

    monkeypatch.setattr(job_processor, "probe_media_file", flaky_probe)
    _, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    store = JobStore(retry_delay_seconds=0.0)
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    assert claimed is media
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is False
    failed_snapshot = store.snapshot()
    assert failed_snapshot["jobs"][0]["state"] == "failed"
    assert failed_snapshot["jobs"][0]["error_string"] == "transient ffprobe failure"

    retried = store.next_media(timeout=1.0)
    assert retried is not None
    assert processor.process_job(retried) is True

    assert probe_calls == 2
    assert len(ffmpeg_calls) == 1
    assert store.snapshot()["jobs"][0]["state"] == "finished"


def test_process_job_already_optimized_source_change_invalidates_output(
    app: AppHarness,
    video_4k_sdr: Path,
    video_4k_hdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Already Done.mkv")
    prepared = app.copy_file(video_4k_sdr, media.optimized_path)
    ensure_newer(prepared, media.source)
    prepared_bytes = prepared.read_bytes()
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    assert claimed is media
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is True
    assert media.optimized_path.read_bytes() == prepared_bytes
    assert store.snapshot()["jobs"] == []

    app.copy_file(video_4k_hdr, media.source)
    output_mtime_ns = media.optimized_path.stat().st_mtime_ns
    source_stat = media.source.stat()
    if source_stat.st_mtime_ns <= output_mtime_ns:
        os.utime(media.source, ns=(source_stat.st_atime_ns, output_mtime_ns + 1_000_000))
    new_media = type(media)(library=app.library, source=media.source)
    assert media.source.stat().st_mtime_ns > output_mtime_ns

    _, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    assert store.enqueue(new_media) is EnqueueOutcome.ENQUEUED
    assert media.optimized_path.exists()
    claimed_new = store.next_media(timeout=0)
    assert claimed_new is not None
    assert claimed_new is new_media

    assert processor.process_job(claimed_new) is True

    assert media.optimized_path.read_bytes() == b"transcoded-output"
    ffmpeg_command = ffmpeg_calls[0]
    assert ffmpeg_command[ffmpeg_command.index("-vf") + 1] == HDR_FILTER
    assert store.snapshot()["jobs"][0]["state"] == "finished"


def test_process_job_cancels_when_source_disappears_during_transcode(
    app: AppHarness,
    video_4k_sdr: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = app.add_source(video_4k_sdr, "Renamed.mkv")
    renamed = media.source.with_name("Moved.mkv")

    def rename_source() -> None:
        media.source.rename(renamed)

    install_fake_media_tools(monkeypatch, after_ffmpeg=rename_source)
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    assert processor.process_job(claimed) is False

    assert store.snapshot()["jobs"] == []
    assert renamed.exists()
    assert not any(path.exists() for path in media.all_temp_paths)
    assert not media.optimized_path.exists()


def test_process_job_cancels_when_source_is_missing_before_processing(
    app: AppHarness,
    video_4k_sdr: Path,
) -> None:
    media = app.add_source(video_4k_sdr, "Missing.mkv")
    store = JobStore()
    assert store.enqueue(media) is EnqueueOutcome.ENQUEUED
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    media.source.unlink()
    assert processor.process_job(claimed) is False

    assert store.snapshot()["jobs"] == []
    assert not any(path.exists() for path in media.all_temp_paths)


def test_process_job_accepts_existing_stem_named_optimized_output(
    app: AppHarness,
    video_4k_sdr: Path,
    video_1080p: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    media = app.add_source(video_4k_sdr, "War Machine (2026) WEBDL-2160p.mp4")
    legacy_output = (app.output_dir / media.source_folder_stub / f"{media.source.stem} - 1080p.mp4").resolve()
    app.copy_file(video_1080p, legacy_output)
    ensure_newer(legacy_output, media.source)
    expected_bytes = legacy_output.read_bytes()
    copy_calls, ffmpeg_calls = install_fake_media_tools(monkeypatch)
    store = JobStore()
    store.enqueue(media)
    claimed = store.next_media(timeout=0)
    assert claimed is not None
    processor = JobProcessor(store, max_transfer_rate_kbps=1000)

    with caplog.at_level(logging.INFO):
        assert processor.process_job(claimed) is True

    assert "Already optimized" in caplog.text
    assert store.snapshot()["jobs"] == []
    assert legacy_output.read_bytes() == expected_bytes
    assert media.optimized_path == legacy_output
    assert not media.optimized_path.with_name(f"{media.source.name} - 1080p.mp4").exists()
    assert copy_calls == []
    assert ffmpeg_calls == []
