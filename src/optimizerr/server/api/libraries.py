from __future__ import annotations

import asyncio
import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from optimizerr.db import Library, MediaFile
from optimizerr.server.services import ServicesDep

router = APIRouter()

# No characters that are invalid in a folder name, and no dot or space at either end.
FOLDER_NAME = re.compile(r'[^<>:"/\\|?*.\s]([^<>:"/\\|?*]*[^<>:"/\\|?*.\s])?')


class LibraryInput(BaseModel):
    name: str
    path: str


class LibraryInfo(BaseModel):
    id: int
    name: str
    path: str
    available: bool
    video_count: int
    folder_count: int
    size_bytes: int


async def to_info(library: Library, session: AsyncSession) -> LibraryInfo:
    query = select(MediaFile.relative_path, MediaFile.size_bytes)
    files = (await session.execute(query.where(MediaFile.library_id == library.id))).all()
    return LibraryInfo(
        id=library.id,
        name=library.name,
        path=library.path,
        available=await asyncio.to_thread(library.is_available),
        video_count=len(files),
        folder_count=count_folders([file.relative_path for file in files]),
        size_bytes=sum(file.size_bytes for file in files),
    )


def count_folders(paths: list[str]) -> int:
    """Count the folders that contain any of the paths, directly or in a subfolder."""
    folders: set[str] = set()
    for path in paths:
        while (path := path.rpartition("/")[0]) and path not in folders:
            folders.add(path)
    return len(folders)


@router.get("/libraries")
async def list_libraries(services: ServicesDep) -> list[LibraryInfo]:
    async with services.db.session() as session:
        libraries = (await session.scalars(select(Library).order_by(Library.name))).all()
        return [await to_info(library, session) for library in libraries]


@router.post("/libraries")
async def create_library(library_input: LibraryInput, services: ServicesDep) -> LibraryInfo:
    if not FOLDER_NAME.fullmatch(library_input.name):
        raise HTTPException(422, "The name is used for a folder in the output directory, but is not valid")
    path = Path(library_input.path.strip())
    if not path.is_absolute() or not path.is_dir():
        raise HTTPException(422, "The path must be the full path of an existing directory")
    library = Library(name=library_input.name, path=str(path))
    async with services.db.session() as session:
        session.add(library)
        try:
            await session.commit()
        except IntegrityError:
            raise HTTPException(409, "A library with this name or path already exists") from None
        info = await to_info(library, session)
    services.live.changed("libraries")
    services.scanner.request_scan()
    return info


@router.delete("/libraries/{library_id}", status_code=204)
async def delete_library(library_id: int, services: ServicesDep) -> None:
    async with services.db.session() as session:
        library = await session.get(Library, library_id)
        if library is None:
            raise HTTPException(404, "Library not found")
        await session.delete(library)
        await session.commit()
    services.live.changed("libraries", "files")
    await services.pool.stop_flows(lambda file: file.library_id == library_id)
