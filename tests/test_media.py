from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from media import probe_media_file, purge_temp_artifacts
from tests.harness import AppHarness, make_source_info


def test_media_paths_for_nested_source(app: AppHarness) -> None:
    source = app.write_bytes_at(app.library / "Action" / "Movie.mkv", b"content")
    info = make_source_info(app.library, source)

    folder_stub = Path("Movies") / "Action"
    local_base = app.temp_root / "optimizerr" / folder_stub

    assert info.library_name == "Movies"
    assert info.source_folder_stub == folder_stub
    assert info.optimized_path == (app.output_dir / folder_stub / "Movie - 1080p.mp4").resolve()
    assert info.optimized_pending_path == (app.output_dir / folder_stub / "Movie - 1080p.pending").resolve()
    assert info.local_copy_path == (local_base / "Movie.mkv").resolve()
    assert info.local_copy_temp_path == (local_base / "Movie.mkv.partial").resolve()
    assert info.transcode_temp_path == (local_base / "Movie.mkv.transcoding").resolve()
    assert info.transcode_finished_path == (local_base / "Movie.mkv.transcoded").resolve()
    assert info.all_temp_paths == [
        info.local_copy_path,
        info.local_copy_temp_path,
        info.transcode_temp_path,
        info.transcode_finished_path,
        info.optimized_pending_path,
    ]


def test_media_paths_for_root_source_and_dotted_filename(app: AppHarness) -> None:
    root_source = app.write_bytes_at(app.library / "Root.mkv", b"content")
    root_info = make_source_info(app.library, root_source)
    assert root_info.source_folder_stub == Path("Movies")
    assert root_info.optimized_path == (app.output_dir / "Movies" / "Root - 1080p.mp4").resolve()
    assert root_info.local_copy_path == (app.temp_root / "optimizerr" / "Movies" / "Root.mkv").resolve()

    dotted_source = app.write_bytes_at(
        app.library / "Dots" / "Movie.2024.1080p.mkv",
        b"content",
    )
    dotted_info = make_source_info(app.library, dotted_source)
    assert dotted_info.optimized_path.name == "Movie.2024.1080p - 1080p.mp4"
    assert dotted_info.local_copy_path.name == "Movie.2024.1080p.mkv"
    assert dotted_info.transcode_temp_path.name == "Movie.2024.1080p.mkv.transcoding"
    assert dotted_info.transcode_finished_path.name == "Movie.2024.1080p.mkv.transcoded"


def test_media_temp_paths_do_not_collide_for_same_stem(app: AppHarness) -> None:
    mkv = app.write_bytes_at(app.library / "Movie.mkv", b"mkv")
    mp4 = app.write_bytes_at(app.library / "Movie.mp4", b"mp4")
    mkv_info = make_source_info(app.library, mkv)
    mp4_info = make_source_info(app.library, mp4)

    assert mkv_info.local_copy_path != mp4_info.local_copy_path
    assert mkv_info.local_copy_temp_path != mp4_info.local_copy_temp_path
    assert mkv_info.transcode_temp_path != mp4_info.transcode_temp_path
    assert mkv_info.transcode_finished_path != mp4_info.transcode_finished_path
    assert mkv_info.optimized_path.name == "Movie.mkv - 1080p.mp4"
    assert mp4_info.optimized_path.name == "Movie.mp4 - 1080p.mp4"
    assert mkv_info.optimized_path != mp4_info.optimized_path
    assert mkv_info.optimized_pending_path != mp4_info.optimized_pending_path


def test_media_probe_properties(
    app: AppHarness,
    video_4k_sdr: Path,
    video_4k_hdr: Path,
    video_1080p: Path,
) -> None:
    sdr_source = app.add_source(video_4k_sdr, "SDR.mkv")
    hdr_source = app.add_source(video_4k_hdr, "HDR.mkv")
    non_4k_source = app.add_source(video_1080p, "Short.mp4")

    sdr = probe_media_file(sdr_source.source)
    hdr = probe_media_file(hdr_source.source)
    non_4k = probe_media_file(non_4k_source.source)

    assert sdr_source.source.stat().st_size == video_4k_sdr.stat().st_size
    assert sdr.is_4k_or_higher
    assert not sdr.is_hdr
    assert sdr.duration_seconds == pytest.approx(1.0, abs=0.2)

    assert hdr.is_4k_or_higher
    assert hdr.is_hdr
    assert hdr.duration_seconds == pytest.approx(1.0, abs=0.2)

    assert not non_4k.is_4k_or_higher
    assert not non_4k.is_hdr


def test_probe_media_file_raises_on_invalid_media(app: AppHarness) -> None:
    source = app.write_bytes_at(app.library / "Broken.mp4", b"not a video")

    with pytest.raises(subprocess.CalledProcessError):
        probe_media_file(source)


def test_purge_temp_artifacts_removes_leftover_temp_root(app: AppHarness) -> None:
    leftover = app.temp_root / "optimizerr" / "Movies" / "Movie.mkv.transcoded"
    leftover.parent.mkdir(parents=True)
    leftover.write_bytes(b"stale transcode")

    purge_temp_artifacts()

    assert not (app.temp_root / "optimizerr").exists()
