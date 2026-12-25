from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from tests.harness import AppHarness, generate_test_video

_BOOTSTRAP_ROOT = Path(tempfile.mkdtemp(prefix="optimizerr-test-bootstrap-"))
_BOOTSTRAP_LIBRARY = _BOOTSTRAP_ROOT / "library"
_BOOTSTRAP_OUTPUT = _BOOTSTRAP_ROOT / "output"
_BOOTSTRAP_LIBRARY.mkdir()
_BOOTSTRAP_OUTPUT.mkdir()

# Modules like media/config/notifications initialize settings at import time.
# Give them valid paths before test modules are collected; individual tests
# override the same settings object through the app fixture.
os.environ["libraries"] = str(_BOOTSTRAP_LIBRARY)
os.environ["output_dir"] = str(_BOOTSTRAP_OUTPUT)
os.environ["notification_urls"] = ""
os.environ["scan_interval_seconds"] = "300"
os.environ["copy_bwlimit_kbps"] = "1000000"
os.environ["http_host"] = "127.0.0.1"
os.environ["http_port"] = "0"


def pytest_sessionfinish() -> None:
    shutil.rmtree(_BOOTSTRAP_ROOT, ignore_errors=True)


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
def app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> AppHarness:
    library = tmp_path / "libraries" / "Movies"
    library.mkdir(parents=True)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    temp_root = tmp_path / "temp"
    temp_root.mkdir()

    from config import settings

    monkeypatch.setattr(settings, "libraries", [library])
    monkeypatch.setattr(settings, "output_dir", output_dir)
    monkeypatch.setattr(settings, "notification_urls", [])
    monkeypatch.setattr(settings, "scan_interval_seconds", 300)
    monkeypatch.setattr(settings, "copy_bwlimit_kbps", 1_000_000)
    monkeypatch.setattr(settings, "http_host", "127.0.0.1")
    monkeypatch.setattr(settings, "http_port", 0)
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))

    return AppHarness(
        tmp_path=tmp_path,
        library=library,
        output_dir=output_dir,
        temp_root=temp_root,
    )
