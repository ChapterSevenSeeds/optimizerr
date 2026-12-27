from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from tests.harness import generate_test_video


@pytest.fixture(scope="session", autouse=True)
def required_tools() -> None:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None]
    if missing:
        pytest.skip(f"Required tools are not installed: {', '.join(missing)}")


@pytest.fixture(scope="session")
def video_4k_sdr(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return generate_test_video(
        tmp_path_factory.mktemp("videos") / "source_4k_sdr.mkv",
        width=3840,
        height=2160,
        duration_seconds=1.0,
    )


@pytest.fixture(scope="session")
def video_4k_hdr(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return generate_test_video(
        tmp_path_factory.mktemp("videos") / "source_4k_hdr.mkv",
        width=3840,
        height=2160,
        hdr=True,
        duration_seconds=1.0,
    )


@pytest.fixture(scope="session")
def video_4k_long(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return generate_test_video(
        tmp_path_factory.mktemp("videos") / "source_4k_long.mkv",
        width=3840,
        height=2160,
        duration_seconds=4.0,
    )


@pytest.fixture(scope="session")
def video_1080p(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return generate_test_video(
        tmp_path_factory.mktemp("videos") / "source_1080p.mp4",
        width=1920,
        height=1080,
        duration_seconds=1.0,
    )
