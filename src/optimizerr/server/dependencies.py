from __future__ import annotations

from fastapi import Request

from optimizerr.db import DatabaseManager
from optimizerr.server.notifications import NotificationService
from optimizerr.server.orchestrator import Orchestrator


def get_orchestrator(request: Request) -> Orchestrator:
    return request.app.state.orchestrator


def get_db(request: Request) -> DatabaseManager:
    return request.app.state.db


def get_notifications(request: Request) -> NotificationService:
    return request.app.state.notifications
