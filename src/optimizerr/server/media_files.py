"""Status changes of media files, shared by the scanner, the worker pool and the API."""

from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy import update

from optimizerr.db import DatabaseManager, MediaFile
from optimizerr.server.notifications import NotificationService

log = logging.getLogger(f"optimizerr.{__name__}")


async def change_status(
    db: DatabaseManager, file_id: int, old: str, new: str, **values: Any
) -> bool:
    """Move a file from `old` to `new`. Does nothing if it is no longer `old`."""
    values = {"status": new, "error": None, "updated_at": time.time(), **values}
    async with db.session() as session:
        changed_id = await session.scalar(
            update(MediaFile)
            .where(MediaFile.id == file_id, MediaFile.status == old)
            .values(values)
            .returning(MediaFile.id)
        )
        await session.commit()
    return changed_id is not None


async def mark_errored(
    db: DatabaseManager, notifications: NotificationService, file: MediaFile, error: Exception
) -> None:
    log.error(f"Failed to optimize {file.source}: {error}")
    if await change_status(db, file.id, file.status, "errored", error=str(error)):
        notifications.notify("Optimization failed", f"Failed to optimize {file.source}: {error}")
