from pathlib import Path
from typing import Annotated

from pydantic import BeforeValidator, field_validator
from pydantic_settings import BaseSettings, NoDecode

type PathList = Annotated[list[Path], NoDecode, BeforeValidator(lambda v: [Path(p.strip()) for p in v.split(",") if p.strip()] if isinstance(v, str) else v)]
type NotificationUrlList = Annotated[list[str], NoDecode, BeforeValidator(lambda v: [u.strip() for u in v.split(",") if u.strip()] if isinstance(v, str) else v)]


class Settings(BaseSettings):
    # Library name is inferred as the last path segment
    libraries: PathList
    output_dir: Path
    scan_interval_seconds: int = 300
    rsync_bwlimit_kbps: int = 20000
    max_jobs: int | None = None
    notification_urls: NotificationUrlList = []
    http_host: str = "0.0.0.0"
    http_port: int = 8080

    @staticmethod
    def check_path(path: Path):
        if not path.is_absolute() or not path.exists():
            raise ValueError(f"{path} must be absolute and exist")
        return path

    @field_validator("libraries")
    @classmethod
    def check_data_dir(cls, v: PathList) -> PathList:
        return [cls.check_path(p) for p in v]

    @field_validator("output_dir")
    @classmethod
    def check_output_dir(cls, v: Path) -> Path:
        return cls.check_path(v)


settings = Settings()  # type: ignore
