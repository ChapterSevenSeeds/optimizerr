from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict

import httpx
import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = REPO_ROOT / "src"


class MediaStream(TypedDict, total=False):
    codec_type: str
    codec_name: str
    width: int
    height: int
    pix_fmt: str
    channels: int
    color_space: str
    color_transfer: str
    color_primaries: str


class MediaFormat(TypedDict):
    format_name: str


class MediaInfo(TypedDict):
    format: MediaFormat
    streams: list[MediaStream]


def run_checked(command: list[str], *, timeout: int = 180) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=timeout)


def generate_test_video(
    path: Path,
    *,
    width: int,
    height: int,
    hdr: bool = False,
    duration_seconds: float = 1.0,
) -> Path:
    """Generate a short synthetic video with a stereo audio track."""
    path.parent.mkdir(parents=True, exist_ok=True)
    command = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"testsrc2=size={width}x{height}:rate=2:duration={duration_seconds}",
        "-f",
        "lavfi",
        "-i",
        f"sine=frequency=440:sample_rate=48000:duration={duration_seconds}",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-ac",
        "2",
        "-shortest",
    ]
    if hdr:
        command += [
            "-color_range",
            "tv",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "smpte2084",
            "-colorspace",
            "bt2020nc",
            "-x264-params",
            "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
        ]
    command.append(str(path))
    run_checked(command)
    return path


def probe_media(path: Path) -> MediaInfo:
    result = run_checked(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ]
    )
    info: MediaInfo = json.loads(result.stdout)
    return info


def stream_of_type(media_info: MediaInfo, codec_type: str) -> MediaStream:
    return next(stream for stream in media_info["streams"] if stream.get("codec_type") == codec_type)


def assert_optimized_output(path: Path, *, hdr: bool = False) -> MediaInfo:
    """Verify the final file is a 1080p H.264/AAC MP4 encoded as expected."""
    assert path.is_file(), f"Expected optimized media at {path}"
    media_info = probe_media(path)
    video = stream_of_type(media_info, "video")
    audio = stream_of_type(media_info, "audio")

    assert "mp4" in media_info["format"]["format_name"]
    assert video.get("codec_name") == "h264"
    assert (video.get("width"), video.get("height")) == (1920, 1080)
    assert video.get("pix_fmt") == "yuv420p"
    assert audio.get("codec_name") == "aac"
    assert audio.get("channels") == 2

    if hdr:
        assert video.get("color_space") == "bt709"
        assert video.get("color_transfer") == "bt709"
        assert video.get("color_primaries") == "bt709"
    return media_info


def copy_file(source: Path, destination: Path) -> Path:
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    return destination


def ensure_newer(path: Path, than: Path) -> None:
    stat = path.stat()
    reference_ns = than.stat().st_mtime_ns
    if stat.st_mtime_ns <= reference_ns:
        os.utime(path, ns=(stat.st_atime_ns, reference_ns + 1_000_000))


class RunningUvicorn:
    """Runs a FastAPI app with its full lifespan on a random localhost port."""

    def __init__(self, app: Any, host: str = "127.0.0.1", port: int = 0) -> None:
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            # On POSIX a port with accepted connections still in TIME_WAIT cannot
            # be rebound after a server/worker is restarted on the same port
            # unless SO_REUSEADDR is set. (Windows does not need or want it.)
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind((host, port))
        self.socket.listen(2048)
        self.socket.setblocking(False)
        self.app: Any = app
        self.host = host
        self.port = self.socket.getsockname()[1]
        config = uvicorn.Config(
            app,
            host=host,
            port=self.port,
            log_level="warning",
            access_log=False,
            lifespan="on",
            # Keep-alive connections from the test HTTP client can otherwise
            # delay graceful shutdown indefinitely.
            timeout_graceful_shutdown=1,
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(
            target=self.server.run,
            kwargs={"sockets": [self.socket]},
            daemon=True,
        )
        self.thread.start()
        deadline = time.time() + 15
        while not self.server.started:
            if time.time() > deadline:
                self.stop()
                raise RuntimeError("Timed out starting uvicorn server")
            time.sleep(0.02)

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=1.5)
        if self.thread.is_alive():
            # Graceful shutdown occasionally waits on keep-alive connections;
            # force the server thread down so tests never hang.
            self.server.force_exit = True
            self.thread.join(timeout=5)
        try:
            self.socket.close()
        except OSError:
            pass


@dataclass
class E2EStack:
    root: Path
    library: Path
    output_dir: Path
    data_dir: Path
    worker_work_dir: Path
    server: RunningUvicorn
    workers: dict[str, RunningUvicorn]
    tokens: dict[str, str]

    @property
    def server_url(self) -> str:
        return self.server.url


def wait_until(
    predicate,
    *,
    timeout: float = 60.0,
    interval: float = 0.1,
    description: str = "condition",
) -> Any:
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            result = predicate()
            if result:
                return result
        except Exception as exc:  # noqa: BLE001 - polling helper surfaces last error
            last_error = exc
        time.sleep(interval)
    if last_error is not None:
        raise AssertionError(f"Timed out waiting for {description}: {last_error}") from last_error
    raise AssertionError(f"Timed out waiting for {description}")


def fetch_stats(server_url: str) -> dict[str, Any]:
    response = httpx.get(f"{server_url}/api/stats", timeout=10.0)
    response.raise_for_status()
    return response.json()


def jobs_by_name(stats: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {job["display_name"]: job for job in stats["jobs"]}
