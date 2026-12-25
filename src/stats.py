from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from pydantic import Field

type ProgressUnit = Literal["bytes", "seconds"]


class ProgressContract(TypedDict):
    unit: ProgressUnit
    processed: float
    total: float
    percent: float | None
    eta_seconds: float | None


class JobBaseContract(TypedDict):
    source_path: str
    display_name: str
    size_bytes: int
    processing_tries: int


class QueuedJobContract(JobBaseContract):
    state: Literal["queued"]


class StartingJobContract(JobBaseContract):
    state: Literal["starting"]


class CopyLocalJobContract(JobBaseContract):
    state: Literal["copy_local"]
    progress: ProgressContract


class FfmpegJobContract(JobBaseContract):
    state: Literal["ffmpeg"]
    progress: ProgressContract


class CopyRemoteJobContract(JobBaseContract):
    state: Literal["copy_remote"]
    progress: ProgressContract


class FinishedJobContract(JobBaseContract):
    state: Literal["finished"]


class FailedJobContract(JobBaseContract):
    state: Literal["failed"]
    error_string: str


type JobContract = Annotated[
    QueuedJobContract
    | StartingJobContract
    | CopyLocalJobContract
    | FfmpegJobContract
    | CopyRemoteJobContract
    | FinishedJobContract
    | FailedJobContract,
    Field(discriminator="state"),
]


class StatsResponseContract(TypedDict):
    generated_at: str
    revision: int
    jobs: list[JobContract]
