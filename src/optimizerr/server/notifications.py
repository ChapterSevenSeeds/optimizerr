from __future__ import annotations

import asyncio
import logging

import apprise
from sqlalchemy import select

from optimizerr.db import DatabaseManager, NotificationTarget

log = logging.getLogger(f"optimizerr.{__name__}")


def mask_apprise_url(url: str) -> str:
    if "://" in url:
        scheme = url.split("://", 1)[0]
        return f"{scheme}://••••••••"
    return "••••••••"


class NotificationService:
    """Sends Apprise notifications using targets stored in the database."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db
        self._tasks: set[asyncio.Task[None]] = set()

    async def _enabled_urls(self) -> list[str]:
        async with self.db.session() as session:
            targets = (
                await session.execute(
                    select(NotificationTarget)
                    .where(NotificationTarget.enabled.is_(True))
                    .order_by(NotificationTarget.id)
                )
            ).scalars().all()
            return [target.url for target in targets]

    async def _send_now(self, urls: list[str], title: str, body: str) -> tuple[bool, str]:
        if not urls:
            return True, "No notification targets are enabled"
        notifier = apprise.Apprise()
        invalid = 0
        for url in urls:
            if not notifier.add(url):
                invalid += 1
                log.error("Failed to add notification URL")
        if len(urls) == invalid:
            return False, "No valid notification URLs are configured"
        try:
            sent = await asyncio.to_thread(notifier.notify, title=title, body=body)
        except Exception as exc:
            log.error(f"Failed to send notification: {exc}")
            return False, f"Failed to send notification: {exc}"
        if not sent:
            log.warning(f"Failed to send notification: {title}")
            return False, "Notification service rejected the message"
        if invalid:
            return True, f"Sent, but {invalid} target URL(s) were invalid"
        return True, "Notification sent"

    def notify(self, title: str, body: str) -> None:
        """Fire-and-forget notification so callers are never blocked by Apprise."""
        task = asyncio.create_task(self._notify_task(title, body))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _notify_task(self, title: str, body: str) -> None:
        try:
            urls = await self._enabled_urls()
            await self._send_now(urls, title, body)
        except Exception:
            log.exception(f"Failed to send notification {title!r}")

    async def test_target(self, url: str) -> tuple[bool, str]:
        return await self._send_now([url], "Optimizerr test notification", "Optimizerr notifications are working.")

    async def wait_idle(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)
