from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path

from optimizerr.shared.models import ProgressContract, WorkerJobSpec, WorkerJobState, WorkerJobStatus

ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MIN_FREE_MARGIN_BYTES = 64 * 1024 * 1024


class WorkerHttpError(Exception):
    def __init__(
        self,
        status_code: int,
        detail: str,
        *,
        received_bytes: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail
        self.received_bytes = received_bytes
        self.code = code


@dataclass
class WorkerJobRuntime:
    attempt_id: str
    spec: WorkerJobSpec
    directory: Path
    state: WorkerJobState = "receiving"
    progress: ProgressContract | None = None
    received_bytes: int = 0
    result_size_bytes: int | None = None
    error_string: str | None = None
    task: asyncio.Task[None] | None = None
    process: asyncio.subprocess.Process | None = None
    shutting_down: bool = False

    @property
    def source_path(self) -> Path:
        return self.directory / "source.bin"

    @property
    def result_path(self) -> Path:
        return self.directory / "result.mp4"

    @property
    def result_temp_path(self) -> Path:
        return self.directory / "result.transcoding"

    @property
    def manifest_path(self) -> Path:
        return self.directory / "manifest.json"

    def to_status(self) -> WorkerJobStatus:
        return WorkerJobStatus(
            attempt_id=self.attempt_id,
            state=self.state,
            progress=self.progress,
            received_bytes=self.received_bytes,
            result_size_bytes=self.result_size_bytes,
            error_string=self.error_string,
        )

    def write_manifest(self) -> None:
        payload = {
            "attempt_id": self.attempt_id,
            "spec": self.spec.model_dump(),
            "state": self.state,
            "received_bytes": self.received_bytes,
            "result_size_bytes": self.result_size_bytes,
            "error_string": self.error_string,
            "updated_at": time.time(),
        }
        temp = self.manifest_path.with_suffix(".json.tmp")
        with temp.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2))
            handle.flush()
            os.fsync(handle.fileno())
        temp.replace(self.manifest_path)

    def append_source_chunk(self, offset: int, data: bytes) -> None:
        exists = self.source_path.exists()
        if not exists and offset != 0:
            raise FileNotFoundError(self.source_path)
        mode = "r+b" if exists else "w+b"
        with self.source_path.open(mode) as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            if offset > size:
                raise OSError(f"Source offset {offset} is beyond written size {size}")
            handle.seek(offset)
            handle.truncate(offset)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())


def fsync_path(path: Path) -> None:
    with path.open("r+b") as handle:
        handle.flush()
        os.fsync(handle.fileno())


def load_job_manifest(directory: Path) -> WorkerJobRuntime:
    data = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    spec = WorkerJobSpec.model_validate(data["spec"])
    received = data.get("received_bytes", 0)
    return WorkerJobRuntime(
        attempt_id=str(data["attempt_id"]),
        spec=spec,
        directory=directory,
        state=data.get("state", "receiving"),
        received_bytes=int(received) if isinstance(received, int) else 0,
        error_string=data.get("error_string"),
        result_size_bytes=data.get("result_size_bytes"),
    )
