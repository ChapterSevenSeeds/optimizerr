from __future__ import annotations

import tempfile
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class ServerSettings(BaseSettings):
    """Server settings from environment variables or a `.env` file.

    Libraries, workers, notifications and the transfer limit are managed in the UI.
    """

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    output_dir: Path
    data_dir: Path = Path("data")
    scan_interval_seconds: float = Field(default=300, gt=0)
    # A new or changed file has to stay the same for this long before it is used.
    settle_seconds: float = Field(default=10, ge=0)
    http_host: str = "0.0.0.0"
    http_port: int = 8080


class WorkerSettings(BaseSettings):
    """Worker settings from environment variables or a `.env` file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    worker_api_key: str = Field(min_length=8)
    worker_work_dir: Path = Path(tempfile.gettempdir()) / "optimizerr-worker"
    worker_host: str = "0.0.0.0"
    worker_port: int = 8081
