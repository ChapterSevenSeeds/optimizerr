from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from main import parse_cli_args
from openapi import build_openapi_document
from tests.harness import REPO_ROOT, SRC_DIR, assert_optimized_output, ensure_newer


def test_parse_cli_args_supports_server_and_openapi_commands() -> None:
    assert parse_cli_args(["server"]).command == "server"
    assert parse_cli_args(["openapi"]).command == "openapi"

    with pytest.raises(SystemExit):
        parse_cli_args([])


def test_openapi_cli_emits_document_without_server_environment() -> None:
    env = os.environ.copy()
    for name in ("libraries", "output_dir", "notification_urls", "scan_interval_seconds", "copy_bwlimit_kbps", "http_host", "http_port"):
        env.pop(name, None)

    result = subprocess.run(
        [sys.executable, str(SRC_DIR / "main.py"), "openapi"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    emitted = json.loads(result.stdout)
    assert emitted == build_openapi_document()


def test_server_cli_processes_library_logs_settings_and_shuts_down_cleanly(
    tmp_path: Path,
    video_4k_sdr: Path,
) -> None:
    library = tmp_path / "libraries" / "Movies"
    library.mkdir(parents=True)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    stale_temp = temp_root / "optimizerr" / "Movies" / "Stale.mkv.transcoded"
    stale_temp.parent.mkdir(parents=True)
    stale_temp.write_bytes(b"left over from previous run")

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
    log_path = tmp_path / "server.log"
    with log_path.open("w+", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            [sys.executable, "-u", str(SRC_DIR / "main.py"), "server"],
            cwd=tmp_path,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if optimized.exists() or process.poll() is not None:
                    break
                time.sleep(0.05)
            assert optimized.exists(), log_path.read_text(encoding="utf-8")
            process.send_signal(signal.SIGINT)
            process.wait(timeout=30)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        log_file.flush()

    output = log_path.read_text(encoding="utf-8")
    assert process.returncode == 0, output
    assert f"Libraries: {library}" in output
    assert f"Output directory: {output_dir}" in output
    assert "Scan interval: 60 seconds" in output
    assert "Copy bandwidth limit: 1000000 KiB/s" in output
    assert "Notification URLs: none" in output
    assert "HTTP stats host: 127.0.0.1" in output
    assert "HTTP stats port: 0" in output
    assert "Shutting down" in output
    assert any("Optimizing file" in line and str(source) in line for line in output.splitlines())
    assert str(video_4k_sdr.stat().st_size) in output
    assert "frame=" not in output
    assert "progress=" not in output
    assert_optimized_output(optimized)
    assert not any(path.is_file() for path in temp_root.rglob("*"))


def _server_env(library: Path, output_dir: Path, temp_root: Path) -> dict[str, str]:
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
    return env


def _run_server_until_logged(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    marker: str,
) -> str:
    with log_path.open("w+", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
        )
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if marker in log_path.read_text(encoding="utf-8") or process.poll() is not None:
                    break
                time.sleep(0.05)
            process.send_signal(signal.SIGINT)
            process.wait(timeout=30)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        log_file.flush()
    assert process.returncode == 0, log_path.read_text(encoding="utf-8")
    return log_path.read_text(encoding="utf-8")


def test_server_cli_does_not_report_existing_stem_named_output_as_orphan(
    tmp_path: Path,
    video_1080p: Path,
) -> None:
    library = tmp_path / "libraries" / "Movies"
    relative_path = Path("W") / "War Machine (2026)" / "War Machine (2026) WEBDL-2160p.mp4"
    source = library / relative_path
    source.parent.mkdir(parents=True)
    shutil.copyfile(video_1080p, source)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    legacy_output = output_dir / "Movies" / relative_path.parent / f"{source.stem} - 1080p.mp4"
    legacy_output.parent.mkdir(parents=True)
    legacy_output.write_bytes(b"legacy output")
    ensure_newer(legacy_output, source)

    output = _run_server_until_logged(
        [sys.executable, "-u", str(SRC_DIR / "main.py"), "server"],
        cwd=tmp_path,
        env=_server_env(library, output_dir, temp_root),
        log_path=tmp_path / "server.log",
        marker="Scan complete",
    )

    assert "Orphaned file in output directory" not in output
    assert legacy_output.read_bytes() == b"legacy output"


def test_server_cli_does_not_duplicate_logs_when_root_logging_is_preconfigured(
    tmp_path: Path,
) -> None:
    library = tmp_path / "libraries" / "Movies"
    library.mkdir(parents=True)
    output_dir = tmp_path / "output"
    output_dir.mkdir()
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    wrapper = tmp_path / "preconfigured_entrypoint.py"
    wrapper.write_text(
        "import logging, runpy, sys\n"
        "logging.basicConfig(level=logging.INFO, format='HOST1 %(message)s')\n"
        "logging.getLogger().addHandler(logging.StreamHandler())\n"
        "main_path = sys.argv[1]\n"
        "sys.argv = sys.argv[1:]\n"
        "runpy.run_path(main_path, run_name='__main__')\n",
        encoding="utf-8",
    )
    env = _server_env(library, output_dir, temp_root)
    env["PYTHONPATH"] = str(SRC_DIR) + os.pathsep + env.get("PYTHONPATH", "")

    output = _run_server_until_logged(
        [sys.executable, "-u", str(wrapper), str(SRC_DIR / "main.py"), "server"],
        cwd=tmp_path,
        env=env,
        log_path=tmp_path / "server.log",
        marker="Scan complete",
    )

    lines = output.splitlines()
    for message in ("Libraries:", "Starting scan thread", "Scan complete"):
        matching = [line for line in lines if message in line]
        assert len(matching) == 1, output
