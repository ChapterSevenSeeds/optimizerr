from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from optimizerr import __version__
from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.db.models import AppSettings
from optimizerr.server.api import (
    jobs_router,
    notifications_router,
    settings_router,
    storage_router,
    workers_router,
)
from optimizerr.server.notifications import NotificationService
from optimizerr.server.orchestrator import Orchestrator
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.shared.models import MessageResponse

DEFAULT_FRONTEND_DIR = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def create_server_app(
    settings: ServerSettings | None = None,
    frontend_dir: Path | None = DEFAULT_FRONTEND_DIR,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if settings is None:
            raise RuntimeError("Server settings are required to run server mode")
        db = await DatabaseManager.open(settings.data_dir / "optimizerr.db")
        async with db.session() as session:
            row = await session.get(AppSettings, 1)
            initial_limit = row.transfer_limit_kbps if row is not None else 20000
        limiter = TransferRateLimiter(initial_limit)
        notifications = NotificationService(db)
        orchestrator = Orchestrator(settings, db, limiter, notifications)
        app.state.db = db
        app.state.limiter = limiter
        app.state.notifications = notifications
        app.state.orchestrator = orchestrator
        await orchestrator.start()
        try:
            yield
        finally:
            await orchestrator.stop()
            await notifications.wait_idle()
            await db.close()

    app = FastAPI(title="Optimizerr Server API", version=__version__, lifespan=lifespan)

    @app.get("/api/health", operation_id="serverHealth", response_model=MessageResponse)
    def health() -> MessageResponse:
        return MessageResponse(message="ok")

    app.include_router(settings_router)
    app.include_router(storage_router)
    app.include_router(workers_router)
    app.include_router(notifications_router)
    app.include_router(jobs_router)

    if frontend_dir is not None and frontend_dir.is_dir():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")

    return app
