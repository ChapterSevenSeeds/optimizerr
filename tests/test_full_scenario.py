from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path

import pytest
from pydantic import TypeAdapter

from file_scanner import VideoFileScanner
from http_stats import start_stats_server
from job_processor import JobProcessor
from config import settings
from jobs import EnqueueOutcome, JobStore
from media import MediaSourceInfo
from stats import StatsResponseContract
from tests.harness import AppHarness, assert_optimized_output, ensure_newer, make_source_info


def test_full_optimizer_scenario(
    app: AppHarness,
    video_4k_sdr: Path,
    video_4k_hdr: Path,
    video_1080p: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Step through the complete scan -> queue -> process -> publish pipeline."""
    # Arrange a library with success, skip, resume, and failure cases.
    regular = app.add_source(video_4k_sdr, "Action/Regular Movie.mkv")
    hdr = app.add_source(video_4k_hdr, "HDR/HDR Movie.mkv")
    non_4k = app.add_source(video_1080p, "Shorts/Short.mp4")

    already_optimized = app.add_source(video_4k_sdr, "Archive/Already Done.mkv")
    app.copy_file(video_1080p, already_optimized.optimized_path)
    ensure_newer(already_optimized.optimized_path, already_optimized.source)
    already_expected = already_optimized.optimized_path.read_bytes()

    reusable_transcode = app.add_source(video_4k_sdr, "Resume/Reusable.mkv")
    prepared_transcode = app.copy_file(video_1080p, reusable_transcode.transcode_finished_path)
    reusable_expected = prepared_transcode.read_bytes()

    broken_source = app.write_bytes_at(app.library / "Broken" / "Broken.mp4", b"not a video")
    broken = make_source_info(app.library, broken_source)

    state_history: list[tuple[str, str]] = []
    store = JobStore(
        notify_update=lambda media, state: state_history.append((media.source.name, state.state)),
        retry_delay_seconds=3600,
    )

    def enqueue_scanned_file(media_file: MediaSourceInfo) -> bool:
        return store.enqueue(media_file) is not EnqueueOutcome.BUSY

    scanner = VideoFileScanner([app.library], 60, enqueue_scanned_file)
    processor = JobProcessor(store, settings.copy_bwlimit_kbps)

    frontend_dir = app.tmp_path / "mock-frontend"
    frontend_dir.mkdir()
    (frontend_dir / "index.html").write_text("<h1>Optimizer</h1>", encoding="utf-8")
    server = start_stats_server("127.0.0.1", 0, store, frontend_dir)
    base_url = f"http://127.0.0.1:{server.port}"

    try:
        with caplog.at_level(logging.INFO):
            # Scan the library into the store and expose the queued jobs via HTTP.
            assert scanner.scan_once() == 6
            with urllib.request.urlopen(f"{base_url}/api/stats") as response:
                queued_snapshot = json.loads(response.read())
            queued = TypeAdapter(StatsResponseContract).validate_python(queued_snapshot)
            assert len(queued["jobs"]) == 6
            assert all(job["state"] == "queued" for job in queued["jobs"])

            # Process every queued job, including the broken file that should fail.
            processed = 0
            while (media := store.next_media(timeout=0)) is not None:
                processor.process_job(media)
                processed += 1
                assert processed <= 10
            assert processed == 6

            with urllib.request.urlopen(f"{base_url}/api/stats") as response:
                finished_snapshot = json.loads(response.read())
            finished = TypeAdapter(StatsResponseContract).validate_python(finished_snapshot)
            jobs_by_name = {job["display_name"]: job for job in finished["jobs"]}
            assert jobs_by_name["Regular Movie.mkv"]["state"] == "finished"
            assert jobs_by_name["HDR Movie.mkv"]["state"] == "finished"
            assert jobs_by_name["Reusable.mkv"]["state"] == "finished"
            assert jobs_by_name["Broken.mp4"]["state"] == "failed"
            assert jobs_by_name["Broken.mp4"]["error_string"]
            assert "Short.mp4" not in jobs_by_name
            assert "Already Done.mkv" not in jobs_by_name
            assert len(finished["jobs"]) == 4

            # A second scan should not re-emit unchanged files.
            assert scanner.scan_once() == 0

        assert "Skipping non-4K file" in caplog.text
        assert "Already optimized" in caplog.text
        assert "Reusing finished transcode" in caplog.text
        assert "Failed to optimize" in caplog.text
        assert ("Regular Movie.mkv", "finished") in state_history
        assert ("Broken.mp4", "failed") in state_history
    finally:
        server.stop()

    # Assert the final filesystem state and encoded outputs.
    assert_optimized_output(regular.optimized_path)
    assert_optimized_output(hdr.optimized_path, hdr=True)
    assert not non_4k.optimized_path.exists()
    assert already_optimized.optimized_path.read_bytes() == already_expected
    assert reusable_transcode.optimized_path.read_bytes() == reusable_expected
    assert_optimized_output(reusable_transcode.optimized_path)
    assert not broken.optimized_path.exists()

    for media in (regular, hdr, non_4k, already_optimized, reusable_transcode, broken):
        assert not any(path.exists() for path in media.all_temp_paths)
