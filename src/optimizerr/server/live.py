from __future__ import annotations

import asyncio
from typing import Literal

from chanx.core.decorators import channel
from chanx.fast_channels.websocket import AsyncJsonWebsocketConsumer
from chanx.messages.base import BaseMessage

Topic = Literal["files", "libraries", "settings", "workers"]

MIN_SECONDS_BETWEEN_MESSAGES = 1


class ChangedMessage(BaseMessage):
    """Tells the UI which data to load again."""

    action: Literal["changed"] = "changed"
    payload: list[Topic]


@channel(name="live", description="Tells the UI what changed")
class LiveConsumer(AsyncJsonWebsocketConsumer):
    channel_layer_alias = "server"
    groups = ["ui"]
    passthrough_events = [ChangedMessage]


class LiveUpdates:
    """Collects changes, so many quick ones reach the UI as a single message."""

    def __init__(self) -> None:
        self._topics: set[Topic] = set()
        self._changed = asyncio.Event()

    def changed(self, *topics: Topic) -> None:
        self._topics.update(topics)
        self._changed.set()

    async def run(self) -> None:
        while True:
            await self._changed.wait()
            self._changed.clear()
            topics, self._topics = self._topics, set()
            await LiveConsumer.broadcast_event(ChangedMessage(payload=sorted(topics)))
            await asyncio.sleep(MIN_SECONDS_BETWEEN_MESSAGES)
