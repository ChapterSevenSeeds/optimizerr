from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from optimizerr.db import DatabaseManager
from optimizerr.db.models import AppSettings, Library

_INVALID_NAME_CHARS = set('<>:"/\\|?*')


class StorageError(Exception):
    """A storage setting is invalid or conflicts with the current configuration."""


@dataclass(frozen=True)
class LibraryInfo:
    id: int
    name: str
    path: Path


def check_directory(raw: str, label: str, *, writable: bool = False) -> Path:
    value = raw.strip()
    if not value:
        raise StorageError(f"{label} must not be empty")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise StorageError(f"{label} must be an absolute path: {value}")
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise StorageError(f"{label} could not be resolved: {exc}") from exc
    if not resolved.is_dir():
        raise StorageError(f"{label} is not an existing directory: {value}")
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise StorageError(f"{label} is not readable: {value}")
    if writable and not os.access(resolved, os.W_OK | os.X_OK):
        raise StorageError(f"{label} is not writable: {value}")
    return resolved


def validate_library_name(raw: str | None, resolved: Path) -> str:
    name = (raw or "").strip() or resolved.name
    if not name:
        raise StorageError("Library name is required for this path")
    if (
        name in (".", "..")
        or name.endswith((" ", "."))
        or any(ch in _INVALID_NAME_CHARS or ord(ch) < 32 for ch in name)
    ):
        raise StorageError(f"Library name is not valid as a folder name: {name}")
    return name


def paths_overlap(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


class StorageConfig:
    """Runtime view of the UI-managed libraries and output directory.

    Loaded at startup and updated after each settings change, so the scanner
    and job manager never read paths from environment settings.
    """

    def __init__(self) -> None:
        self.libraries: dict[int, LibraryInfo] = {}
        self.output_dir: Path | None = None

    async def load(self, db: DatabaseManager) -> None:
        async with db.session() as session:
            rows = (
                await session.execute(select(Library).order_by(Library.id))
            ).scalars().all()
            settings = await session.get(AppSettings, 1)
            self.libraries = {
                row.id: LibraryInfo(id=row.id, name=row.name, path=Path(row.path))
                for row in rows
            }
            self.output_dir = (
                Path(settings.output_dir)
                if settings is not None and settings.output_dir
                else None
            )

    def library(self, library_id: int | None) -> LibraryInfo | None:
        if library_id is None:
            return None
        return self.libraries.get(library_id)
