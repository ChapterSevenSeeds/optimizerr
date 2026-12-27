from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from optimizerr.server import worker_connection
from tests.harness import Stack, generate_video


@pytest.fixture
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Stack]:
    monkeypatch.setattr(worker_connection, "RECONNECT_SECONDS", 0.2)
    stack = Stack(tmp_path)
    yield stack
    stack.close()


@pytest.fixture(scope="session")
def videos(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("videos")


@pytest.fixture(scope="session")
def video_4k(videos: Path) -> Path:
    return generate_video(videos / "4k.mkv", width=3840, height=2160)


@pytest.fixture(scope="session")
def video_4k_hdr(videos: Path) -> Path:
    return generate_video(videos / "4k_hdr.mkv", width=3840, height=2160, hdr=True)


@pytest.fixture(scope="session")
def video_4k_long(videos: Path) -> Path:
    return generate_video(videos / "4k_long.mkv", width=3840, height=2160, seconds=40)


@pytest.fixture(scope="session")
def video_4k_long_mp4(videos: Path) -> Path:
    """Its index is at the end, so it can't be transcoded before all of it has arrived."""
    return generate_video(videos / "4k_long.mp4", width=3840, height=2160, seconds=40)


@pytest.fixture(scope="session")
def video_1080p(videos: Path) -> Path:
    return generate_video(videos / "1080p.mp4", width=1920, height=1080)
