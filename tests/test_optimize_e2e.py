from __future__ import annotations

import logging
import os
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

from stats import StatsTracker
from tests.harness import SRC_DIR, AppHarness, assert_optimized_output

if TYPE_CHECKING:
    from media import MediaSourceInfo


def test_optimizes_4k_sdr_video(app: AppHarness, video_4k_sdr) -> None:
    info = app.add_source(video_4k_sdr, "Action/Movie.mkv")
    assert info.is_4k_or_higher
    assert not info.is_hdr

    app.main.process_job(info)

    assert info.optimized_path == app.output_dir / "Movies" / "Action" / "Movie - 1080p.mp4"
    assert_optimized_output(info.optimized_path)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_optimizes_4k_hdr_video(app: AppHarness, video_4k_hdr) -> None:
    info = app.add_source(video_4k_hdr, "HDR Movie.mkv")
    assert info.is_4k_or_higher
    assert info.is_hdr

    app.main.process_job(info)

    assert_optimized_output(info.optimized_path, hdr=True)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_skips_non_4k_video(app: AppHarness, video_1080p, caplog) -> None:
    info = app.add_source(video_1080p, "Movie.mp4")
    assert not info.is_4k_or_higher

    with caplog.at_level(logging.INFO, logger="optimizerr"):
        assert app.main.process_job(info)

    assert "Skipping non-4K file" in caplog.text
    assert str(info.size_bytes) in caplog.text
    assert not info.optimized_path.exists()
    assert not any(path.exists() for path in info.all_temp_paths)


def test_failed_source_is_queued_again_on_next_scan(
    app: AppHarness,
    caplog,
) -> None:
    broken = app.write_bytes_at(app.library / "Broken.mp4", b"not a video")
    jobs: queue.Queue[MediaSourceInfo | None] = queue.Queue()
    stop_event = threading.Event()
    tracker = StatsTracker()

    with caplog.at_level(logging.INFO, logger="optimizerr"):
        app.main.produce_jobs(jobs, stop_event, tracker=tracker)
        assert jobs.qsize() == 1
        jobs.put(None)
        app.main.consume_jobs(jobs, tracker)
        assert "Failed to probe" in caplog.text
        assert broken.exists()

        app.main.produce_jobs(jobs, stop_event, tracker=tracker)

    assert jobs.qsize() == 1


def test_local_copy_path_does_not_duplicate_extension(app: AppHarness, video_4k_sdr) -> None:
    info = app.add_source(video_4k_sdr, "Action/Movie.mkv")

    assert info.local_copy_path.name == "Movie.mkv"
    assert info.transcode_temp_path.name == "Movie.mkv.transcoding"
    assert info.transcode_finished_path.name == "Movie.mkv.transcoded"


def test_local_copy_uses_progress_and_temp_extension(
    app: AppHarness,
    video_4k_sdr,
    monkeypatch,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    source_bytes = info.source.read_bytes()
    app.write_bytes_at(info.local_copy_temp_path, source_bytes[: max(1, len(source_bytes) // 2)])
    calls: list[tuple[Path, Path, int]] = []
    real_copy = app.main.copy_with_progress

    def spy(source, destination, *, bwlimit_kbps, on_progress):
        calls.append((source, destination, bwlimit_kbps))
        return real_copy(source, destination, bwlimit_kbps=bwlimit_kbps, on_progress=on_progress)

    monkeypatch.setattr(app.main, "copy_with_progress", spy)

    assert app.main.ensure_local_copy(info)
    assert calls == [(info.source, info.local_copy_temp_path, app.config.settings.copy_bwlimit_kbps)]
    assert not info.local_copy_temp_path.exists()
    assert info.local_copy_path.read_bytes() == source_bytes


def test_updates_stale_local_copy(
    app: AppHarness,
    video_4k_sdr,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    source_bytes = info.source.read_bytes()
    app.write_bytes_at(info.local_copy_path, b"stale copy")

    with caplog.at_level(logging.INFO, logger="optimizerr"):
        assert app.main.ensure_local_copy(info)

    assert "Copying" in caplog.text
    assert info.local_copy_path.read_bytes() == source_bytes
    assert not info.local_copy_temp_path.exists()


def test_tracker_records_local_copy_and_transcode_progress(app: AppHarness, video_4k_sdr) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    tracker = StatsTracker()
    tracker.start_job(info.source, info.size_bytes)

    assert app.main.ensure_local_copy(info, tracker)
    snapshot = tracker.snapshot()
    current = snapshot["current"]
    assert current is not None
    assert current["state"] == "copy_local"
    assert current["progress"] == {
        "unit": "bytes",
        "processed": float(info.size_bytes),
        "total": float(info.size_bytes),
        "percent": 100.0,
        "eta_seconds": 0.0,
    }

    assert app.main.transcode_media_file(info, tracker)
    snapshot = tracker.snapshot()
    current = snapshot["current"]
    assert current is not None
    assert current["state"] == "ffmpeg"
    assert current["progress"] is not None
    assert current["progress"]["unit"] == "seconds"
    assert current["progress"]["percent"] == 100.0
    assert current["progress"]["eta_seconds"] == 0.0


def test_reuses_finished_transcode(
    app: AppHarness,
    video_4k_sdr,
    video_1080p,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    prepared = app.copy_file(video_1080p, info.transcode_finished_path)
    expected_bytes = prepared.read_bytes()

    with caplog.at_level(logging.INFO, logger="optimizerr"):
        app.main.process_job(info)

    assert "Reusing finished transcode" in caplog.text
    assert info.optimized_path.read_bytes() == expected_bytes
    assert_optimized_output(info.optimized_path)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_overwrites_partial_pending_copy(
    app: AppHarness,
    video_4k_sdr,
    video_1080p,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    prepared = app.copy_file(video_1080p, info.transcode_finished_path)
    expected_bytes = prepared.read_bytes()
    app.write_bytes_at(info.optimized_pending_path, expected_bytes[: max(1, len(expected_bytes) // 2)])

    with caplog.at_level(logging.INFO, logger="optimizerr"):
        app.main.process_job(info)

    assert "Copying" in caplog.text
    assert info.optimized_path.read_bytes() == expected_bytes
    assert_optimized_output(info.optimized_path)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_reuses_completed_pending_copy(
    app: AppHarness,
    video_4k_sdr,
    video_1080p,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    prepared = app.copy_file(video_1080p, info.transcode_finished_path)
    expected_bytes = prepared.read_bytes()
    app.copy_file(prepared, info.optimized_pending_path)

    with caplog.at_level(logging.INFO, logger="optimizerr"):
        app.main.process_job(info)

    assert "Reusing completed pending copy" in caplog.text
    assert info.optimized_path.read_bytes() == expected_bytes
    assert_optimized_output(info.optimized_path)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_skips_already_optimized_file(
    app: AppHarness,
    video_4k_sdr,
    video_1080p,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    app.copy_file(video_1080p, info.optimized_path)
    expected_bytes = info.optimized_path.read_bytes()

    with caplog.at_level(logging.INFO, logger="optimizerr"):
        app.main.process_job(info)

    assert "Already optimized" in caplog.text
    assert "Optimization started" not in caplog.text
    assert info.optimized_path.read_bytes() == expected_bytes
    assert not any(path.exists() for path in info.all_temp_paths)


def test_cli_script_processes_library(tmp_path, video_4k_sdr) -> None:
    library = tmp_path / "libraries" / "Movies"
    library.mkdir(parents=True)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    relative_path = Path("Very Long Folder Name") / "Another Very Long Folder Name" / "Movie.mkv"
    source = library / relative_path
    source.parent.mkdir(parents=True)
    shutil.copyfile(video_4k_sdr, source)
    optimized = output_dir / "Movies" / relative_path.parent / "Movie - 1080p.mp4"

    env = os.environ.copy()
    env.update(
        {
            "libraries": str(library),
            "output_dir": str(output_dir),
            "scan_interval_seconds": "60",
            "copy_bwlimit_kbps": "1000000",
            "notification_urls": "",
            "http_host": "127.0.0.1",
            "http_port": "0",
            "TMPDIR": str(temp_root),
            "NO_COLOR": "1",
        }
    )
    process = subprocess.Popen(
        [sys.executable, str(SRC_DIR / "main.py")],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if optimized.exists():
                break
            if process.poll() is not None:
                break
            time.sleep(0.05)
        assert optimized.exists(), "Optimizer did not produce the expected output in time"
        process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=30)
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()

    assert process.returncode == 0, f"stdout:\n{stdout}\nstderr:\n{stderr}"
    output = stdout + stderr
    assert any("Optimizing file" in line and str(source) in line for line in output.splitlines())
    assert str(video_4k_sdr.stat().st_size) in output
    assert "frame=" not in output
    assert "progress=" not in output
    assert_optimized_output(optimized)
    assert not any(path.is_file() for path in temp_root.rglob("*"))
