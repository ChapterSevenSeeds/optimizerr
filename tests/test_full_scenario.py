from __future__ import annotations

import json
import logging
import queue
import threading
import urllib.request
from typing import TYPE_CHECKING

from http_stats import create_stats_server
from stats import StatsTracker
from tests.harness import AppHarness, assert_optimized_output

if TYPE_CHECKING:
    from media import MediaSourceInfo


def test_full_optimizer_scenario(
    app: AppHarness,
    video_4k_sdr,
    video_4k_hdr,
    video_1080p,
    caplog,
) -> None:
    """Run one complete scan/process scenario through the real system pipeline."""
    # Arrange a library with a mix of files and pre-existing intermediate states.
    regular = app.add_source(video_4k_sdr, "Action/Regular Movie.mkv")
    hdr = app.add_source(video_4k_hdr, "HDR/HDR Movie.mkv")
    non_4k = app.add_source(video_1080p, "Shorts/Short.mp4")

    already_optimized = app.add_source(video_4k_sdr, "Archive/Already Done.mkv")
    app.copy_file(video_1080p, already_optimized.optimized_path)
    already_expected = already_optimized.optimized_path.read_bytes()

    reusable_transcode = app.add_source(video_4k_sdr, "Resume/Reusable.mkv")
    prepared_transcode = app.copy_file(video_1080p, reusable_transcode.transcode_finished_path)
    reusable_expected = prepared_transcode.read_bytes()

    frontend_dir = app.tmp_path / "mock-frontend"
    frontend_dir.mkdir()
    (frontend_dir / "index.html").write_text("<h1>Optimizer</h1>", encoding="utf-8")
    tracker = StatsTracker()
    server = create_stats_server("127.0.0.1", 0, tracker, frontend_dir)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    jobs: queue.Queue[MediaSourceInfo | None] = queue.Queue()
    stop_event = threading.Event()
    try:
        with caplog.at_level(logging.INFO, logger="optimizerr"):
            # Scan the library and expose the queued work through the stats API.
            app.main.produce_jobs(jobs, stop_event, log_orphans=True, tracker=tracker)
            with urllib.request.urlopen(f"{base_url}/api/stats") as response:
                queued_stats = json.loads(response.read())
            assert queued_stats["current"] is None
            assert len(queued_stats["queue"]) == 5

            # Process everything in the queue, then expose the finished state.
            jobs.put(None)
            app.main.consume_jobs(jobs, tracker)

            with urllib.request.urlopen(f"{base_url}/api/stats") as response:
                finished_stats = json.loads(response.read())
            assert finished_stats["current"] is None
            assert finished_stats["queue"] == []

            # A second scan should not requeue completed/permanently skipped sources.
            app.main.produce_jobs(jobs, stop_event, tracker=tracker)
            assert jobs.qsize() == 0

        assert "Skipping non-4K file" in caplog.text
        assert "Already optimized" in caplog.text
        assert "Reusing finished transcode" in caplog.text
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=5)

    # Assert the final filesystem state and encoded outputs.
    assert_optimized_output(regular.optimized_path)
    assert_optimized_output(hdr.optimized_path, hdr=True)
    assert not non_4k.optimized_path.exists()
    assert already_optimized.optimized_path.read_bytes() == already_expected
    assert reusable_transcode.optimized_path.read_bytes() == reusable_expected
    assert_optimized_output(reusable_transcode.optimized_path)

    for media_file in (regular, hdr, non_4k, already_optimized, reusable_transcode):
        assert not any(path.exists() for path in media_file.all_temp_paths)
