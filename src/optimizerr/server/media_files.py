from __future__ import annotations

import logging
import time
from typing import Any

from sqlalchemy import update

from optimizerr.db import DatabaseManager, MediaFile
from optimizerr.server.live import LiveUpdates
from optimizerr.server.notifications import NotificationService

log = logging.getLogger(f"optimizerr.{__name__}")


class MediaFiles:
    """Status changes of media files, shared by the scanner, the worker pool and the API."""

    def __init__(
        self, db: DatabaseManager, live: LiveUpdates, notifications: NotificationService
    ) -> None:
        self.db = db
        self.live = live
        self.notifications = notifications

    async def change_status(self, file_id: int, old: str, new: str, **values: Any) -> bool:
        """Move a file from `old` to `new`. Does nothing if it is no longer `old`."""
        values = {"status": new, "error": None, "updated_at": time.time(), **values}
        async with self.db.session() as session:
            changed_id = await session.scalar(
                update(MediaFile)
                .where(MediaFile.id == file_id, MediaFile.status == old)
                .values(values)
                .returning(MediaFile.id)
            )
            await session.commit()
        self.live.changed("files")
        return changed_id is not None

    async def mark_errored(self, file: MediaFile, error: Exception) -> None:
        log.error(f"Failed to optimize {file.source}: {error}")
        if await self.change_status(file.id, file.status, "errored", error=str(error)):
            self.notifications.notify(
                "Optimization failed", f"Failed to optimize {file.source}: {error}"
            )
