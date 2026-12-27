from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from optimizerr import __version__
from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.live import register_live_channel
from optimizerr.server.api import libraries, media_files, notifications, settings, workers
from optimizerr.server.api.live import LiveConsumer, send_updates
from optimizerr.server.live import LiveUpdates
from optimizerr.server.media_files import MediaFiles
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.scanner import Scanner
from optimizerr.server.services import Services
from optimizerr.server.worker_pool import WorkerPool

FRONTEND_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def create_server_app(server_settings: ServerSettings | None) -> FastAPI:
    """Create the server. Without settings it can only describe its API."""
    register_live_channel("server")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        assert server_settings is not None
        db = await DatabaseManager.open(server_settings.data_dir / "optimizerr.db")
        app_settings = await db.app_settings()
        limiter = TransferRateLimiter(app_settings.transfer_limit_kbps)
        live = LiveUpdates()
        notifier = NotificationService(db)
        media_files = MediaFiles(db, live, notifier)
        started = app_settings.start_workers_automatically
        pool = WorkerPool(server_settings, db, limiter, live, notifier, media_files, started)
        scanner = Scanner(db, live, pool)
        services = Services(
            server_settings, db, limiter, live, notifier, media_files, pool, scanner
        )
        app.state.services = services

        await pool.open()
        background = [
            asyncio.create_task(send_updates(services)),
            asyncio.create_task(scanner.run()),
            asyncio.create_task(pool.requeue_interrupted()),
        ]
        yield
        for task in background:
            task.cancel()
        await asyncio.wait(background)
        await pool.close()
        await notifier.wait_idle()
        await db.close()

    app = FastAPI(
        title="Optimizerr API",
        version=__version__,
        lifespan=lifespan,
        generate_unique_id_function=lambda route: route.name,
    )
    for module in (libraries, media_files, notifications, settings, workers):
        app.include_router(module.router, prefix="/api")
    app.router.add_websocket_route("/api/live", LiveConsumer.as_asgi())
    if FRONTEND_DIR.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True))
    return app
