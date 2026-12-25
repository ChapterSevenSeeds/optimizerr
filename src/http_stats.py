from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Protocol

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from stats import StatsResponseContract

DEFAULT_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend" / "dist"


class StatsStore(Protocol):
    def snapshot(self) -> StatsResponseContract: ...


def create_app(
    store: StatsStore | None = None,
    frontend_dir: Path | None = DEFAULT_FRONTEND_DIR,
) -> FastAPI:
    app = FastAPI(title="Optimizerr Stats API", version="1.0.0")

    @app.get(
        "/api/stats",
        operation_id="getStats",
        summary="Get the current optimizer queue and job progress",
        response_model=StatsResponseContract,
    )
    def get_stats() -> StatsResponseContract:
        if store is None:
            raise RuntimeError("Stats store is not configured")
        return store.snapshot()

    if frontend_dir is not None and frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=frontend_dir, html=True), name="frontend")

    return app


class StatsServer:
    def __init__(self, server: uvicorn.Server, thread: threading.Thread, port: int) -> None:
        self._server = server
        self._thread = thread
        self.port = port

    def stop(self) -> None:
        self._server.should_exit = True
        self._thread.join()


def start_stats_server(
    host: str,
    port: int,
    store: StatsStore,
    frontend_dir: Path = DEFAULT_FRONTEND_DIR,
) -> StatsServer:
    app = create_app(store, frontend_dir)
    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="stats-http", daemon=True)
    thread.start()

    deadline = time.monotonic() + 5.0
    while not server.started:
        if not thread.is_alive():
            raise OSError(f"Failed to start HTTP stats server on {host}:{port}")
        if time.monotonic() >= deadline:
            server.should_exit = True
            raise OSError(f"Timed out starting HTTP stats server on {host}:{port}")
        time.sleep(0.01)

    bound_port = port
    if server.servers and server.servers[0].sockets:
        bound_port = server.servers[0].sockets[0].getsockname()[1]
    return StatsServer(server, thread, bound_port)
