from optimizerr.server.api.jobs import router as jobs_router
from optimizerr.server.api.notifications import router as notifications_router
from optimizerr.server.api.settings import router as settings_router
from optimizerr.server.api.storage import router as storage_router
from optimizerr.server.api.workers import router as workers_router

__all__ = [
    "jobs_router",
    "notifications_router",
    "settings_router",
    "storage_router",
    "workers_router",
]
