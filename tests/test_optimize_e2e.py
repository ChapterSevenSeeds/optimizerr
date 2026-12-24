import logging
import os
import shutil
import subprocess
import sys

from tests.harness import SRC_DIR, AppHarness, assert_optimized_output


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


def test_skips_non_4k_video(app: AppHarness, video_1080p) -> None:
    info = app.add_source(video_1080p, "Movie.mp4")
    assert not info.is_4k_or_higher

    app.main.process_job(info)

    assert not info.optimized_path.exists()
    assert not any(path.exists() for path in info.all_temp_paths)


def test_reuses_finished_local_copy(
    app: AppHarness,
    video_4k_sdr,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    app.copy_file(info.source, info.local_copy_finished_path)

    with caplog.at_level(logging.INFO, logger="rich"):
        app.main.process_job(info)

    assert "Reusing finished local copy" in caplog.text
    assert_optimized_output(info.optimized_path)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_resumes_partial_local_copy(
    app: AppHarness,
    video_4k_sdr,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    source_bytes = info.source.read_bytes()
    app.write_bytes_at(info.local_copy_temp_path, source_bytes[: max(1, len(source_bytes) // 2)])

    with caplog.at_level(logging.INFO, logger="rich"):
        app.main.process_job(info)

    assert "Resuming local copy" in caplog.text
    assert_optimized_output(info.optimized_path)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_reuses_finished_transcode(
    app: AppHarness,
    video_4k_sdr,
    video_1080p,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    prepared = app.copy_file(video_1080p, info.transcode_finished_path)
    expected_bytes = prepared.read_bytes()

    with caplog.at_level(logging.INFO, logger="rich"):
        app.main.process_job(info)

    assert "Reusing finished transcode" in caplog.text
    assert info.optimized_path.read_bytes() == expected_bytes
    assert_optimized_output(info.optimized_path)
    assert not any(path.exists() for path in info.all_temp_paths)


def test_resumes_partial_pending_copy(
    app: AppHarness,
    video_4k_sdr,
    video_1080p,
    caplog,
) -> None:
    info = app.add_source(video_4k_sdr, "Movie.mkv")
    prepared = app.copy_file(video_1080p, info.transcode_finished_path)
    expected_bytes = prepared.read_bytes()
    app.write_bytes_at(info.optimized_pending_path, expected_bytes[: max(1, len(expected_bytes) // 2)])

    with caplog.at_level(logging.INFO, logger="rich"):
        app.main.process_job(info)

    assert "Resuming copy to" in caplog.text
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

    with caplog.at_level(logging.INFO, logger="rich"):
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

    with caplog.at_level(logging.INFO, logger="rich"):
        app.main.process_job(info)

    assert "Already optimized" in caplog.text
    assert info.optimized_path.read_bytes() == expected_bytes
    assert not any(path.exists() for path in info.all_temp_paths)


def test_cli_script_processes_library(tmp_path, video_4k_sdr) -> None:
    library = tmp_path / "libraries" / "Movies"
    library.mkdir(parents=True)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    shutil.copyfile(video_4k_sdr, library / "Movie.mkv")

    env = os.environ.copy()
    env.update(
        {
            "libraries": str(library),
            "output_dir": str(output_dir),
            "max_jobs": "1",
            "scan_interval_seconds": "60",
            "rsync_bwlimit_kbps": "1000000",
            "notification_urls": "",
            "TMPDIR": str(temp_root),
            "NO_COLOR": "1",
        }
    )
    result = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py")],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert result.returncode == 0, f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    assert_optimized_output(output_dir / "Movies" / "Movie - 1080p.mp4")
    assert not any(path.is_file() for path in temp_root.rglob("*"))
