"""Messages between the server and its workers."""

from __future__ import annotations

from typing import Literal

from chanx.messages.base import BaseMessage
from pydantic import BaseModel


class FileVersion(BaseModel):
    """Identifies a media file, as long as it does not change."""

    file_id: int
    size_bytes: int
    mtime_ns: int
    name: str


class WorkerJob(BaseModel):
    file: FileVersion
    # A worker can already be transcoding while it still receives the file.
    state: Literal["receiving", "transcoding", "finished", "failed"]
    received_bytes: int
    result_bytes: int
    progress: float
    error: str | None


class WorkerState(BaseModel):
    protocol_version: int
    encoder: str
    free_disk_bytes: int
    job: WorkerJob | None


class WorkerStateMessage(BaseMessage):
    """Sent by a worker when the server connects and whenever its state changes."""

    action: Literal["state"] = "state"
    payload: WorkerState
