from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import pytest

from file_scanner import VideoFileScanner
from media import MediaSourceInfo


def write_video(path: Path, content: bytes = b"video") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def test_scanner_validates_constructor_inputs(tmp_path: Path) -> None:
    library = tmp_path / "Movies"
    library.mkdir()
    loose_file = tmp_path / "not-a-directory.mp4"
    loose_file.write_bytes(b"x")

    with pytest.raises(ValueError, match="sources list cannot be empty"):
        VideoFileScanner([], 60, lambda _media: True)
    with pytest.raises(ValueError, match="rescan_interval_seconds must be positive"):
        VideoFileScanner([library], 0, lambda _media: True)
    with pytest.raises(ValueError, match="Directory is not absolute"):
        VideoFileScanner([Path("relative-library")], 60, lambda _media: True)
    with pytest.raises(ValueError, match="Directory does not exist"):
        VideoFileScanner([tmp_path / "missing"], 60, lambda _media: True)
    with pytest.raises(ValueError, match="Path is not a directory"):
        VideoFileScanner([loose_file], 60, lambda _media: True)


def test_scan_once_detects_new_modified_and_recreated_videos(tmp_path: Path) -> None:
    library = tmp_path / "Movies"
    movie = write_video(library / "Action" / "Movie.mkv", b"first")
    write_video(library / "Trailers" / "Trailer.mp4", b"another video")
    notes = library / "notes.txt"
    notes.write_text("not a video", encoding="utf-8")

    callbacks: list[tuple[Path, Path]] = []
    scan_completed = 0

    def on_file(media: MediaSourceInfo) -> bool:
        callbacks.append((media.library, media.source))
        return True

    def on_scan_complete() -> None:
        nonlocal scan_completed
        scan_completed += 1

    scanner = VideoFileScanner([library], 60, on_file, on_scan_complete)

    # First scan discovers both video containers, ignoring the text file.
    assert scanner.scan_once() == 2
    assert set(callbacks) == {(library, movie), (library, library / "Trailers" / "Trailer.mp4")}
    assert scan_completed == 1

    # Unchanged files are cached.
    assert scanner.scan_once() == 0
    assert len(callbacks) == 2

    # Modifying a file re-emits it.
    movie.write_bytes(b"changed and longer")
    assert scanner.scan_once() == 1
    assert callbacks[-1] == (library, movie)

    # Adding a new file emits only the new file.
    second = write_video(library / "Second.mp4", b"new")
    assert scanner.scan_once() == 1
    assert callbacks[-1] == (library, second)

    # Deleting a file removes it from the cache without emitting anything.
    movie.unlink()
    assert scanner.scan_once() == 0
    assert len(callbacks) == 4

    # Recreating the deleted file emits it again because its cache entry was pruned.
    write_video(movie, b"changed and longer")
    assert scanner.scan_once() == 1
    assert callbacks[-1] == (library, movie)


def test_scan_once_isolates_callback_failures(tmp_path: Path) -> None:
    library = tmp_path / "Movies"
    good = write_video(library / "Good.mkv")
    bad = write_video(library / "Bad.mkv")
    calls: list[Path] = []

    def on_file(media: MediaSourceInfo) -> bool:
        calls.append(media.source)
        if media.source == bad:
            raise RuntimeError("enqueue failed")
        return True

    scanner = VideoFileScanner([library], 60, on_file)

    assert scanner.scan_once() == 1
    assert set(calls) == {good, bad}

    # The good file is cached; the failed file is retried on the next scan.
    calls.clear()
    assert scanner.scan_once() == 0
    assert calls == [bad]


def test_scan_complete_callback_errors_do_not_break_caching(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    library = tmp_path / "Movies"
    write_video(library / "Movie.mkv")

    def failing_scan_complete() -> None:
        raise RuntimeError("complete hook failed")

    scanner = VideoFileScanner([library], 60, lambda _media: True, failing_scan_complete)

    with caplog.at_level(logging.ERROR):
        assert scanner.scan_once() == 1
    assert "Error in scan complete callback" in caplog.text

    with caplog.at_level(logging.ERROR):
        assert scanner.scan_once() == 0


def test_background_scanner_discovers_files_and_stops(tmp_path: Path) -> None:
    library = tmp_path / "Movies"
    movie = write_video(library / "Movie.mkv")
    discovered = threading.Event()
    callbacks: list[tuple[Path, Path]] = []

    def on_file(media: MediaSourceInfo) -> bool:
        callbacks.append((media.library, media.source))
        discovered.set()
        return True

    scanner = VideoFileScanner([library], 60, on_file)
    scanner.start()
    try:
        assert discovered.wait(timeout=2.0)
        assert callbacks == [(library, movie)]
        assert scanner.is_alive()
    finally:
        scanner.stop()

    assert not scanner.is_alive()


def test_scan_once_retries_files_rejected_by_callback(tmp_path: Path) -> None:
    library = tmp_path / "Movies"
    busy = write_video(library / "Busy.mkv")
    ready = write_video(library / "Ready.mkv")
    calls: list[Path] = []

    def on_file(media: MediaSourceInfo) -> bool:
        calls.append(media.source)
        return media.source != busy

    scanner = VideoFileScanner([library], 60, on_file)

    assert scanner.scan_once() == 1
    assert set(calls) == {busy, ready}

    calls.clear()
    assert scanner.scan_once() == 0
    assert calls == [busy]


def test_scan_once_uses_only_path_and_mtime_for_cache(tmp_path: Path) -> None:
    library = tmp_path / "Movies"
    movie = write_video(library / "Movie.mkv", b"first")
    calls: list[Path] = []

    def on_file(media: MediaSourceInfo) -> bool:
        calls.append(media.source)
        return True

    scanner = VideoFileScanner([library], 60, on_file)
    assert scanner.scan_once() == 1
    assert calls == [movie]

    original_stat = movie.stat()
    movie.write_bytes(b"different size")
    os.utime(movie, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert scanner.scan_once() == 0
    assert calls == [movie]

    os.utime(movie, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns + 1_000_000))
    assert scanner.scan_once() == 1
    assert calls == [movie, movie]
