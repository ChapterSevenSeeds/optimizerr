from __future__ import annotations

import shutil
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.harness import SRC_DIR, AppHarness, generate_test_video


@pytest.fixture(scope="session", autouse=True)
def required_tools() -> None:
    missing = [tool for tool in ("ffmpeg", "ffprobe", "rsync") if shutil.which(tool) is None]
    if missing:
        pytest.skip(f"Required tools are not installed: {', '.join(missing)}")


@pytest.fixture(scope="session")
def video_4k_sdr(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return generate_test_video(
        tmp_path_factory.mktemp("videos") / "source_4k_sdr.mkv",
        width=3840,
        height=2160,
    )


@pytest.fixture(scope="session")
def video_4k_hdr(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return generate_test_video(
        tmp_path_factory.mktemp("videos") / "source_4k_hdr.mkv",
        width=3840,
        height=2160,
        hdr=True,
    )


@pytest.fixture(scope="session")
def video_1080p(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return generate_test_video(
        tmp_path_factory.mktemp("videos") / "source_1080p.mp4",
        width=1920,
        height=1080,
    )


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[AppHarness]:
    library = tmp_path / "libraries" / "Movies"
    library.mkdir(parents=True)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    temp_root = tmp_path / "temp"
    temp_root.mkdir()

    monkeypatch.setenv("libraries", str(library))
    monkeypatch.setenv("output_dir", str(output_dir))
    monkeypatch.setenv("notification_urls", "")
    monkeypatch.setenv("rsync_bwlimit_kbps", "1000000")
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    monkeypatch.syspath_prepend(str(SRC_DIR))

    for module_name in ("main", "media", "config"):
        sys.modules.pop(module_name, None)

    import config
    import main
    import media

    harness = AppHarness(
        tmp_path=tmp_path,
        library=library,
        output_dir=output_dir,
        temp_root=temp_root,
        config=config,
        media=media,
        main=main,
    )
    yield harness

    for module_name in ("main", "media", "config"):
        sys.modules.pop(module_name, None)
