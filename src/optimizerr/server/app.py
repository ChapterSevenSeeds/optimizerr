from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from optimizerr import __version__
from optimizerr.config import ServerSettings
from optimizerr.db import AppSettings, DatabaseManager
from optimizerr.server.api import libraries, media_files, notifications, settings, workers
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.scanner import Scanner
from optimizerr.server.services import Services
from optimizerr.server.worker_pool import WorkerPool

FRONTEND_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def create_server_app(server_settings: ServerSettings | None) -> FastAPI:
    """Create the server. Without settings it can only describe its API."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        assert server_settings is not None
        db = await DatabaseManager.open(server_settings.data_dir / "optimizerr.db")
        async with db.session() as session:
            app_settings = await session.get_one(AppSettings, 1)
        limiter = TransferRateLimiter(app_settings.transfer_limit_kbps)
        notifier = NotificationService(db)
        pool = WorkerPool(server_settings, db, limiter, notifier)
        scanner = Scanner(server_settings, db, notifier, pool)
        app.state.services = Services(server_settings, db, limiter, notifier, pool, scanner)

        await pool.start()
        scanning = asyncio.create_task(scanner.run())
        yield
        scanning.cancel()
        await asyncio.wait([scanning])
        await pool.stop()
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
    if FRONTEND_DIR.is_dir():
        app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True))
    return app
