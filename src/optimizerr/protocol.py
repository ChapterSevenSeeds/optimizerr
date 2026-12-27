"""Messages a worker sends to the server."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


class WorkerStatus(BaseModel):
    protocol_version: int
    encoder: str
    free_disk_bytes: int


class WorkerJob(BaseModel):
    state: Literal["receiving", "transcoding", "finished", "failed"]
    received_bytes: int
    result_bytes: int
    progress: float
    error: str | None
