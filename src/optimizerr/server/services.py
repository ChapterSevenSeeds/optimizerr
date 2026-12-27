from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from optimizerr.config import ServerSettings
from optimizerr.db import DatabaseManager
from optimizerr.server.live import LiveUpdates
from optimizerr.server.media_files import MediaFiles
from optimizerr.server.notifications import NotificationService
from optimizerr.server.rate_limiter import TransferRateLimiter
from optimizerr.server.scanner import Scanner
from optimizerr.server.worker_pool import WorkerPool


@dataclass
class Services:
    """Everything the API routes need, created once when the server starts."""

    settings: ServerSettings
    db: DatabaseManager
    limiter: TransferRateLimiter
    live: LiveUpdates
    notifications: NotificationService
    media_files: MediaFiles
    pool: WorkerPool
    scanner: Scanner


def get_services(request: Request) -> Services:
    return request.app.state.services


ServicesDep = Annotated[Services, Depends(get_services)]
