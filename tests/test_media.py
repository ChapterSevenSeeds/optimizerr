from __future__ import annotations

from pathlib import Path

import pytest

from media import probe_media_file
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


def test_media_probe_properties(
    app: AppHarness,
    video_4k_sdr: Path,
    video_4k_hdr: Path,
    video_1080p: Path,
) -> None:
    sdr = app.add_source(video_4k_sdr, "SDR.mkv")
    hdr = app.add_source(video_4k_hdr, "HDR.mkv")
    non_4k = app.add_source(video_1080p, "Short.mp4")

    assert sdr.size_bytes == video_4k_sdr.stat().st_size
    assert sdr.is_4k_or_higher
    assert not sdr.is_hdr
    assert sdr.duration_seconds == pytest.approx(1.0, abs=0.2)

    assert hdr.is_4k_or_higher
    assert hdr.is_hdr
    assert hdr.duration_seconds == pytest.approx(1.0, abs=0.2)

    assert not non_4k.is_4k_or_higher
    assert not non_4k.is_hdr


def test_probe_media_file_captures_probe_errors(app: AppHarness) -> None:
    source = app.write_bytes_at(app.library / "Broken.mp4", b"not a video")

    info = probe_media_file(app.library, source)

    assert info.source == source
    assert info.size_bytes == len(b"not a video")
    assert info.source_version == (source.stat().st_mtime_ns, len(b"not a video"))
    assert info.probe_error is not None
    assert not info.is_4k_or_higher
    assert not info.is_hdr
    assert info.duration_seconds == 0.0
