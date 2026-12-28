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


class DeviceStats(BaseModel):
    """The load of a CPU or GPU, and of the memory it uses."""

    percent: float
    # In degrees Celsius, or None when it cannot be read.
    temperature: float | None
    memory_used_bytes: int
    memory_total_bytes: int


class WorkerStats(BaseModel):
    cpu: DeviceStats
    gpu: DeviceStats | None


class WorkerState(BaseModel):
    protocol_version: int
    encoder: str
    free_disk_bytes: int
    job: WorkerJob | None
    # None until the first measurement. Older workers do not send it.
    stats: WorkerStats | None = None


class WorkerStateMessage(BaseMessage):
    """Sent by a worker when the server connects and whenever its state changes."""

    action: Literal["state"] = "state"
    payload: WorkerState
