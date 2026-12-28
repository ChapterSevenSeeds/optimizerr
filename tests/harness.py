from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import uvicorn

from optimizerr.config import ServerSettings
from optimizerr.server.app import create_server_app

API_KEY = "test-api-key"
MAIN = Path(__file__).parents[1] / "src" / "main.py"


def generate_video(path: Path, *, width: int, height: int, hdr: bool = False, seconds: float = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    hdr_options = [
        "-color_primaries", "bt2020", "-color_trc", "smpte2084", "-colorspace", "bt2020nc",
        "-color_range", "tv",
        "-x264-params", "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc",
    ]  # fmt: skip
    command = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "lavfi", "-i", f"testsrc2=size={width}x{height}:rate=5:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac",
        *(hdr_options if hdr else []),
        str(path),
    ]  # fmt: skip
    subprocess.run(command, check=True, timeout=120)
    return path


def read_streams(path: Path) -> list[dict[str, Any]]:
    command = ["ffprobe", "-v", "error", "-of", "json", "-show_streams", str(path)]
    return json.loads(subprocess.run(command, check=True, capture_output=True).stdout)["streams"]


def assert_optimized(path: Path) -> None:
    streams = read_streams(path)
    video = next(stream for stream in streams if stream["codec_type"] == "video")
    audio = next(stream for stream in streams if stream["codec_type"] == "audio")
    assert video["codec_name"] == "h264"
    assert (video["width"], video["height"]) == (1920, 1080)
    assert video["pix_fmt"] == "yuv420p"
    assert audio["codec_name"] == "aac"


def wait_until(condition: Callable[[], Any], description: str, timeout: float = 60) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := condition():
            return result
        time.sleep(0.05)
    raise AssertionError(f"Timed out waiting for {description}")


class WorkerProcess:
    """A real worker, on a local port."""

    def __init__(self, work_dir: Path, port: int = 0) -> None:
        if port == 0:
            with socket.socket() as free:
                free.bind(("127.0.0.1", 0))
                port = free.getsockname()[1]
        self.port = port
        self.url = f"http://127.0.0.1:{port}"
        environment = {
            **os.environ,
            "worker_api_key": API_KEY,
            "worker_work_dir": str(work_dir),
            "worker_host": "127.0.0.1",
            "worker_port": str(port),
        }
        # Windows can only ask a process to stop when it has its own group.
        flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        self.process = subprocess.Popen(
            [sys.executable, str(MAIN), "worker"], env=environment, creationflags=flags
        )
        wait_until(self._responds, "the worker to start")

    def _responds(self) -> bool:
        try:
            return httpx.get(f"{self.url}/v1/job").status_code == 401
        except httpx.TransportError:
            return False

    def stop(self) -> None:
        self.process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
        self.process.wait(timeout=20)


class RunningServer:
    """The server in a thread, so tests can change its constants."""

    def __init__(self, app: Any) -> None:
        self.socket = socket.socket()
        if os.name != "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.socket.bind(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.socket.getsockname()[1]}"
        config = uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=1)
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, args=([self.socket],), daemon=True)
        self.thread.start()
        wait_until(lambda: self.server.started, "the app to start")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=20)
        assert not self.thread.is_alive(), "The app did not shut down"
        self.socket.close()


class Stack:
    """A server with one library, and any number of workers."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.library = root / "movies"
        self.output = root / "output"
        self.library.mkdir()
        self.output.mkdir()
        self.workers: list[WorkerProcess] = []
        self.server: RunningServer | None = None
        self.start_server()
        self.change_settings(scan_interval_seconds=0.3, settle_seconds=0.2)

    def start_server(self) -> None:
        settings = ServerSettings(output_dir=self.output, data_dir=self.root / "data")
        self.server = RunningServer(create_server_app(settings))
        self.api = httpx.Client(base_url=f"{self.server.url}/api", timeout=30)

    def stop_server(self) -> None:
        self.api.close()
        if self.server is not None:
            self.server.stop()
            self.server = None

    def change_settings(self, **changes: Any) -> dict[str, Any]:
        settings = {**self.api.get("/settings").json(), **changes}
        response = self.api.put("/settings", json=settings)
        response.raise_for_status()
        return response.json()

    def add_library(self) -> int:
        response = self.api.post("/libraries", json={"name": "Movies", "path": str(self.library)})
        response.raise_for_status()
        return response.json()["id"]

    def start_worker(self, port: int = 0) -> WorkerProcess:
        worker = WorkerProcess(self.root / f"worker-{len(self.workers)}", port)
        self.workers.append(worker)
        return worker

    def add_worker(self) -> dict[str, Any]:
        worker = self.start_worker()
        body = {
            "name": f"Worker {worker.port}",
            "url": worker.url,
            "api_key": API_KEY,
            "enabled": True,
        }
        response = self.api.post("/workers", json=body)
        response.raise_for_status()
        return {**body, "id": response.json()["id"]}

    def stop_worker(self, worker: WorkerProcess) -> None:
        self.workers.remove(worker)
        worker.stop()

    def files(self, status: str, search: str = "") -> list[dict[str, Any]]:
        response = self.api.get("/files", params={"status": status, "search": search})
        response.raise_for_status()
        return response.json()["files"]

    def names(self, status: str, search: str = "") -> list[str]:
        return [Path(file["path"]).name for file in self.files(status, search)]

    def wait_for(self, status: str, name: str) -> dict[str, Any]:
        def find() -> dict[str, Any] | None:
            return next((f for f in self.files(status) if Path(f["path"]).name == name), None)

        return wait_until(find, f"{name} to be {status}")

    def current_step(self) -> str | None:
        jobs = [worker["job"] for worker in self.api.get("/workers").json() if worker["job"]]
        return jobs[0]["step"] if jobs else None

    def wait_for_step(self, step: str) -> None:
        wait_until(lambda: self.current_step() == step, f"the step {step!r}")

    def close(self) -> None:
        self.stop_server()
        for worker in list(self.workers):
            self.stop_worker(worker)
