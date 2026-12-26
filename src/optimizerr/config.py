from __future__ import annotations

import logging
import socket
import tempfile
from pathlib import Path
from typing import Annotated

from pydantic import BeforeValidator, Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

type PathList = Annotated[
    list[Path],
    NoDecode,
    BeforeValidator(
        lambda v: [Path(p.strip()) for p in v.split(",") if p.strip()] if isinstance(v, str) else v
    ),
]
def _require_absolute_existing_dir(path: Path, label: str) -> Path:
    resolved = path.expanduser()
    if not resolved.is_absolute() or not resolved.exists() or not resolved.is_dir():
        raise ValueError(f"{label} must be an absolute existing directory: {path}")
    return resolved


class ServerSettings(BaseSettings):
    """Bootstrap configuration for the server mode.

    Runtime configuration (transfer limit, workers, notifications) lives in the
    SQLite database and is managed through the web UI. The fields below are
    only read from the environment and are needed before the database exists.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    libraries: PathList
    output_dir: Path
    data_dir: Path = Field(default_factory=lambda: Path.cwd() / "data")
    scan_interval_seconds: int = 300
    http_host: str = "0.0.0.0"
    http_port: int = 8080

    # Tunables, mostly for tests / advanced deployments.
    settle_seconds: float = 60.0
    source_watch_interval_seconds: float = 5.0
    worker_poll_interval_seconds: float = 2.0
    worker_offline_threshold_seconds: float = 15.0
    worker_offline_grace_seconds: float = 900.0
    max_processing_tries: int = 3

    @field_validator("libraries")
    @classmethod
    def check_libraries(cls, value: PathList) -> PathList:
        if not value:
            raise ValueError("At least one library is required")
        return [_require_absolute_existing_dir(path, "Library") for path in value]

    @field_validator("output_dir")
    @classmethod
    def check_output_dir(cls, value: Path) -> Path:
        return _require_absolute_existing_dir(value, "output_dir")

    @field_validator("data_dir")
    @classmethod
    def check_data_dir(cls, value: Path) -> Path:
        path = value.expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @field_validator("settle_seconds", "source_watch_interval_seconds", "worker_poll_interval_seconds")
    @classmethod
    def check_positive_float(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("must be positive")
        return value

    def log_summary(self, log: logging.Logger) -> None:
        log.info(f"Libraries: {', '.join(str(path) for path in self.libraries)}")
        log.info(f"Output directory: {self.output_dir}")
        log.info(f"Data directory: {self.data_dir}")
        log.info(f"Scan interval: {self.scan_interval_seconds} seconds")
        log.info(f"HTTP server: {self.http_host}:{self.http_port}")
        log.info("Transfer limit, workers and notifications are configured in the UI")
        log.info("v1 copy_bwlimit_kbps and notification_urls environment variables are ignored")


class WorkerSettings(BaseSettings):
    """Configuration for worker mode."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", populate_by_name=True)

    worker_api_key: str
    worker_work_dir: Path = Field(
        default_factory=lambda: Path(tempfile.gettempdir()) / "optimizerr-worker"
    )
    worker_host: str = "0.0.0.0"
    worker_port: int = 8081
    worker_name: str = Field(default_factory=socket.gethostname)
    worker_max_parallel_jobs: int = Field(default=1, frozen=True)

    @field_validator("worker_api_key")
    @classmethod
    def check_api_key(cls, value: str) -> str:
        if len(value.strip()) < 8:
            raise ValueError("worker_api_key must be at least 8 characters")
        return value.strip()

    @field_validator("worker_work_dir")
    @classmethod
    def check_work_dir(cls, value: Path) -> Path:
        path = value.expanduser().resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path
