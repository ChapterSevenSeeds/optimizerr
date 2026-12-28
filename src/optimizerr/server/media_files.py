from __future__ import annotations

import logging
import time
from typing import Any, Literal

from sqlalchemy import func, select, update

from optimizerr.db import DatabaseManager, MediaFile
from optimizerr.server.live import LiveUpdates
from optimizerr.server.notifications import NotificationService

log = logging.getLogger(f"optimizerr.{__name__}")

# The positions before and after all files, whatever their status.
TOP_OF_QUEUE = select(func.coalesce(func.min(MediaFile.queue_position), 0) - 1).scalar_subquery()
BOTTOM_OF_QUEUE = select(func.coalesce(func.max(MediaFile.queue_position), 0) + 1).scalar_subquery()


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
        now = time.time()
        values = {"status": new, "error": None, "updated_at": now, **values}
        if old == "processing" and new != "queued":
            values["processing_seconds"] = now - MediaFile.processing_started_at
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

    async def requeue(self, file_id: int, to: Literal["top", "bottom"]) -> bool:
        """Queue a finished or errored file again. Does nothing if it is neither."""
        position = TOP_OF_QUEUE if to == "top" else BOTTOM_OF_QUEUE
        values = {"queue_position": position, "needs_settle": False, "processing_seconds": None}
        for old in ("finished", "errored"):
            if await self.change_status(file_id, old, "queued", **values):
                return True
        return False

    async def move(self, file_id: int, to: Literal["up", "down", "top", "bottom"]) -> bool:
        """Move a file within the queue. Does nothing if it is no longer queued."""
        position = MediaFile.queue_position
        queued = select(MediaFile).where(MediaFile.status == "queued").limit(1)
        async with self.db.session() as session:
            file = await session.scalar(queued.where(MediaFile.id == file_id))
            if file is None:
                return False
            if to == "top":
                file.queue_position = TOP_OF_QUEUE
            elif to == "bottom":
                file.queue_position = BOTTOM_OF_QUEUE
            else:
                old = file.queue_position
                if to == "up":
                    neighbor = queued.where(position < old).order_by(position.desc())
                else:
                    neighbor = queued.where(position > old).order_by(position)
                if other := await session.scalar(neighbor):
                    file.queue_position, other.queue_position = other.queue_position, old
            await session.commit()
        self.live.changed("files")
        return True

    async def mark_errored(self, file: MediaFile, error: Exception) -> None:
        log.error(f"Failed to optimize {file.source}: {error}")
        if await self.change_status(file.id, file.status, "errored", error=str(error)):
            self.notifications.notify(
                "Optimization failed", f"Failed to optimize {file.source}: {error}"
            )
