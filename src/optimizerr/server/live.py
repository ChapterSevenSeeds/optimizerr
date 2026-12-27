from __future__ import annotations

import asyncio
from typing import Literal

Topic = Literal["files", "libraries", "settings", "workers"]


class LiveUpdates:
    """Collects what changed, for `api/live.py` to send to the UI."""

    def __init__(self) -> None:
        self._topics: set[Topic] = set()
        self._changed = asyncio.Event()

    def changed(self, *topics: Topic) -> None:
        self._topics.update(topics)
        self._changed.set()

    async def wait(self) -> set[Topic]:
        """Wait for changes, and return everything that changed since the last call."""
        await self._changed.wait()
        self._changed.clear()
        topics, self._topics = self._topics, set()
        return topics
