"""The WebSocket that keeps the UI up to date.

A message holds the same data as the GET endpoint it is named after. Files are the
exception: the UI shows filtered parts of them, so it is only told to load those again.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from chanx.core.decorators import channel
from chanx.fast_channels.websocket import AsyncJsonWebsocketConsumer
from chanx.messages.base import BaseMessage

from optimizerr.server.api.libraries import LibraryInfo, list_libraries
from optimizerr.server.api.settings import SettingsInfo, get_settings
from optimizerr.server.api.workers import WorkerInfo, list_workers
from optimizerr.server.services import Services

log = logging.getLogger(f"optimizerr.{__name__}")

# Progress changes many times per second.
MIN_SECONDS_BETWEEN_UPDATES = 0.5


class WorkersMessage(BaseMessage):
    action: Literal["workers"] = "workers"
    payload: list[WorkerInfo]


class LibrariesMessage(BaseMessage):
    action: Literal["libraries"] = "libraries"
    payload: list[LibraryInfo]


class SettingsMessage(BaseMessage):
    action: Literal["settings"] = "settings"
    payload: SettingsInfo


class FilesChangedMessage(BaseMessage):
    action: Literal["files_changed"] = "files_changed"
    payload: None = None


@channel(name="live", description="Keeps the UI up to date")
class LiveConsumer(AsyncJsonWebsocketConsumer):
    channel_layer_alias = "server"
    groups = ["ui"]
    passthrough_events = [WorkersMessage, LibrariesMessage, SettingsMessage, FilesChangedMessage]


async def send_updates(services: Services) -> None:
    while True:
        topics = await services.live.wait()
        try:
            if "workers" in topics:
                message = WorkersMessage(payload=await list_workers(services))
                await LiveConsumer.broadcast_event(message)
            if "libraries" in topics:
                message = LibrariesMessage(payload=await list_libraries(services))
                await LiveConsumer.broadcast_event(message)
            if "settings" in topics:
                message = SettingsMessage(payload=await get_settings(services))
                await LiveConsumer.broadcast_event(message)
            if "files" in topics:
                await LiveConsumer.broadcast_event(FilesChangedMessage())
        except Exception:
            log.exception("Could not update the UI")
        await asyncio.sleep(MIN_SECONDS_BETWEEN_UPDATES)
