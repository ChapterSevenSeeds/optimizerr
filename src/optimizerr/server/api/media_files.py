from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from sqlalchemy import func, select

from optimizerr.db import MediaFile
from optimizerr.server.media_files import change_status
from optimizerr.server.services import ServicesDep

router = APIRouter()

PAGE_SIZE = 100


class MediaFileInfo(BaseModel):
    id: int
    path: str
    error: str | None


class MediaFileList(BaseModel):
    total: int
    files: list[MediaFileInfo]


@router.get("/files")
async def list_files(
    status: Literal["pending", "queued", "processing", "finished", "skipped", "errored"],
    services: ServicesDep,
    search: str = "",
) -> MediaFileList:
    """The first files with a status: the queue in order, anything else newest first."""
    query = select(MediaFile).where(MediaFile.status == status)
    if search:
        query = query.where(MediaFile.relative_path.icontains(search, autoescape=True))
    if status == "queued":
        ordered = query.order_by(MediaFile.updated_at, MediaFile.id)
    else:
        ordered = query.order_by(MediaFile.updated_at.desc(), MediaFile.id.desc())
    async with services.db.session() as session:
        total = await session.scalar(query.with_only_columns(func.count(MediaFile.id)))
        files = (await session.scalars(ordered.limit(PAGE_SIZE))).all()
    return MediaFileList(
        total=total or 0,
        files=[MediaFileInfo(id=f.id, path=str(f.source), error=f.error) for f in files],
    )


@router.post("/files/{file_id}/finish", status_code=204)
async def finish_file(file_id: int, services: ServicesDep) -> None:
    """Mark a queued file as finished without processing it."""
    if not await change_status(services.db, file_id, "queued", "finished"):
        raise HTTPException(409, "The file is no longer queued")


@router.post("/files/{file_id}/retry", status_code=204)
async def retry_file(file_id: int, services: ServicesDep) -> None:
    if not await change_status(services.db, file_id, "errored", "pending"):
        raise HTTPException(409, "The file is no longer errored")
    services.scanner.request_scan()
