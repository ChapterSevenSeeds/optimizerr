from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

ProgressUnit = Literal["bytes", "seconds"]
JobState = Literal["queued", "uploading", "transcoding", "downloading", "finished", "failed"]
WorkerJobState = Literal["receiving", "transcoding", "transcoded", "failed"]


class ProgressContract(BaseModel):
    unit: ProgressUnit
    processed: float
    total: float
    percent: float | None
    eta_seconds: float | None


class JobContract(BaseModel):
    id: int
    source_path: str
    display_name: str
    output_path: str
    state: JobState
    progress: ProgressContract | None = None
    worker_id: int | None = None
    worker_name: str | None = None
    processing_tries: int
    error_string: str | None = None
    next_retry_at: datetime | None = None


class WorkerContract(BaseModel):
    id: int
    name: str
    url: str
    enabled: bool
    online: bool
    api_key_set: bool
    last_seen_at: datetime | None = None
    version: str | None = None
    free_disk_bytes: int | None = None
    current_job_id: int | None = None
    protocol_ok: bool | None = None
    last_error: str | None = None


class WorkerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=500)
    api_key: str = Field(min_length=8, max_length=500)
    enabled: bool = True


class WorkerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, min_length=1, max_length=500)
    api_key: str | None = Field(default=None, min_length=8, max_length=500)
    enabled: bool | None = None


class WorkerTestResult(BaseModel):
    ok: bool
    message: str
    version: str | None = None
    free_disk_bytes: int | None = None


class SettingsContract(BaseModel):
    transfer_limit_kbps: int = Field(ge=0, description="Global transfer limit in KiB/s. 0 means unlimited.")


class NotificationContract(BaseModel):
    id: int
    name: str
    url_masked: str
    url_set: bool
    enabled: bool


class NotificationCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    url: str = Field(min_length=1, max_length=1000)
    enabled: bool = True


class NotificationUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    url: str | None = Field(default=None, min_length=1, max_length=1000)
    enabled: bool | None = None


class NotificationTestResult(BaseModel):
    ok: bool
    message: str


class StatsResponseContract(BaseModel):
    generated_at: datetime
    revision: int
    transfer_limit_kbps: int
    jobs: list[JobContract]
    workers: list[WorkerContract]


# ----- Worker protocol -----


class WorkerJobSpec(BaseModel):
    source_size_bytes: int = Field(ge=0)
    source_mtime_ns: int
    duration_seconds: float = Field(ge=0)
    is_hdr: bool
    profile: Literal["1080p-v1"] = "1080p-v1"
    source_name: str = "source"


class WorkerJobStatus(BaseModel):
    attempt_id: str
    state: WorkerJobState
    progress: ProgressContract | None = None
    received_bytes: int = 0
    result_size_bytes: int | None = None
    error_string: str | None = None


class WorkerStatusResponse(BaseModel):
    protocol_version: int
    version: str
    worker_name: str
    free_disk_bytes: int
    job: WorkerJobStatus | None = None


class WorkerUploadResponse(BaseModel):
    received_bytes: int
    state: WorkerJobState


class WorkerErrorResponse(BaseModel):
    detail: str
    received_bytes: int | None = None


class ProtocolMismatch(BaseModel):
    detail: str
    server_protocol_version: int
    worker_protocol_version: int | None = None


# ----- OpenAPI request/response wrappers where FastAPI needs a concrete model -----


class MessageResponse(BaseModel):
    message: str



