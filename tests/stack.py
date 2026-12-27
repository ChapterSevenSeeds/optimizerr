from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx

from optimizerr.config import ServerSettings, WorkerSettings
from optimizerr.server.app import create_server_app
from optimizerr.worker.app import create_worker_app
from tests.harness import RunningUvicorn

FAST_SERVER_DEFAULTS: dict[str, Any] = {
    "scan_interval_seconds": 1,
    "settle_seconds": 0.35,
    "source_watch_interval_seconds": 0.1,
    "worker_poll_interval_seconds": 0.12,
    # Kept loose enough that CPU-heavy ffmpeg transcodes on CI cannot cause
    # spurious offline transitions in in-process test servers.
    "worker_offline_threshold_seconds": 4.0,
    "worker_offline_grace_seconds": 0.8,
    "max_processing_tries": 3,
    "http_host": "127.0.0.1",
    "http_port": 0,
}


class Stack:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.library = root / "libraries" / "Movies"
        self.output_dir = root / "output"
        self.data_dir = root / "data"
        self.worker_work_dir = root / "worker-work"
        for path in (self.library, self.output_dir, self.data_dir, self.worker_work_dir):
            path.mkdir(parents=True, exist_ok=True)
        self.server: RunningUvicorn | None = None
        self.workers: dict[str, RunningUvicorn] = {}
        self.api_keys: dict[str, str] = {}
        self.worker_ports: dict[str, int] = {}
        self.storage_configured = False

    def server_settings(self, **overrides: Any) -> ServerSettings:
        values = {**FAST_SERVER_DEFAULTS, **overrides}
        return ServerSettings(data_dir=self.data_dir, **values)

    def configure_storage(
        self, *, library_name: str = "Movies", configure_output: bool = True
    ) -> None:
        assert self.server is not None
        response = httpx.post(
            f"{self.server.url}/api/libraries",
            json={"name": library_name, "path": str(self.library)},
            timeout=10,
        )
        response.raise_for_status()
        if configure_output:
            response = httpx.put(
                f"{self.server.url}/api/output-directory",
                json={"path": str(self.output_dir)},
                timeout=10,
            )
            response.raise_for_status()
        self.storage_configured = True

    def start_server(
        self,
        *,
        frontend_dir: Path | None = None,
        configure: bool = True,
        **overrides: Any,
    ) -> str:
        settings = self.server_settings(**overrides)
        app = create_server_app(settings, frontend_dir=frontend_dir)
        self.server = RunningUvicorn(app)
        if configure and not self.storage_configured:
            self.configure_storage()
        return self.server.url

    def stop_server(self) -> None:
        if self.server is not None:
            self.server.stop()
            self.server = None

    def start_worker(
        self,
        name: str,
        *,
        api_key: str | None = None,
        port: int = 0,
        work_dir: Path | None = None,
    ) -> RunningUvicorn:
        api_key = api_key or f"api-key-{name}-12345"
        self.api_keys[name] = api_key
        settings = WorkerSettings(
            worker_api_key=api_key,
            worker_work_dir=work_dir or (self.worker_work_dir / name),
            worker_host="127.0.0.1",
            worker_port=port,
            worker_name=name,
        )
        app = create_worker_app(settings)
        worker = RunningUvicorn(app, port=port)
        self.workers[name] = worker
        self.worker_ports[name] = worker.port
        return worker

    def stop_worker(self, name: str) -> None:
        worker = self.workers.pop(name, None)
        if worker is not None:
            worker.stop()

    def register_worker(self, name: str, *, enabled: bool = True) -> dict[str, Any]:
        assert self.server is not None
        response = httpx.post(
            f"{self.server.url}/api/workers",
            json={
                "name": name,
                "url": self.workers[name].url,
                "api_key": self.api_keys[name],
                "enabled": enabled,
            },
            timeout=10,
        )
        response.raise_for_status()
        return response.json()

    def stop_all(self) -> None:
        for name in list(self.workers):
            self.stop_worker(name)
        self.stop_server()
