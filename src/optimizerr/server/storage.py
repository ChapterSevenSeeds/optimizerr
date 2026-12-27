from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select

from optimizerr.db import DatabaseManager
from optimizerr.db.models import AppSettings, Library


@dataclass(frozen=True)
class LibraryInfo:
    id: int
    name: str
    path: Path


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
