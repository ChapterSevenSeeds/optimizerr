from __future__ import annotations

import math
from typing import Annotated, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from optimizerr.db import MediaFile
from optimizerr.server.services import ServicesDep

router = APIRouter()

PAGE_SIZE = 25


class MediaFileInfo(BaseModel):
    id: int
    path: str
    size_bytes: int
    error: str | None
    # When it got its status, in seconds since 1970.
    updated_at: float
    # How long the flow took. Only finished and errored files have it.
    processing_seconds: float | None


class MediaFileList(BaseModel):
    total: int
    pages: int
    files: list[MediaFileInfo]


class FileMove(BaseModel):
    to: Literal["up", "down", "top", "bottom"]


class FileRequeue(BaseModel):
    to: Literal["top", "bottom"]


@router.get("/files")
async def list_files(
    status: Literal["queued", "processing", "finished", "errored"],
    services: ServicesDep,
    search: str = "",
    page: Annotated[int, Query(ge=1)] = 1,
) -> MediaFileList:
    """A page of the files with a status: the queue in order, anything else newest first."""
    query = select(MediaFile).where(MediaFile.status == status)
    if search:
        query = query.where(MediaFile.relative_path.icontains(search, autoescape=True))
    if status == "queued":
        ordered = query.order_by(MediaFile.queue_position)
    else:
        ordered = query.order_by(MediaFile.updated_at.desc(), MediaFile.id.desc())
    async with services.db.session() as session:
        total = await session.scalar(query.with_only_columns(func.count(MediaFile.id))) or 0
        ordered = ordered.offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
        files = (await session.scalars(ordered)).all()
    return MediaFileList(
        total=total,
        pages=math.ceil(total / PAGE_SIZE),
        files=[
            MediaFileInfo(
                id=f.id,
                path=str(f.source),
                size_bytes=f.size_bytes,
                error=f.error,
                updated_at=f.updated_at,
                processing_seconds=f.processing_seconds,
            )
            for f in files
        ],
    )


@router.post("/files/{file_id}/finish", status_code=204)
async def finish_file(file_id: int, services: ServicesDep) -> None:
    """Mark a queued file as finished without processing it."""
    if not await services.media_files.change_status(file_id, "queued", "finished"):
        raise HTTPException(409, "The file is no longer queued")


@router.post("/files/{file_id}/move", status_code=204)
async def move_file(file_id: int, move: FileMove, services: ServicesDep) -> None:
    """Move a file within the queue."""
    if not await services.media_files.move(file_id, move.to):
        raise HTTPException(409, "The file is no longer queued")


@router.post("/files/{file_id}/requeue", status_code=204)
async def requeue_file(file_id: int, requeue: FileRequeue, services: ServicesDep) -> None:
    """Queue a finished or errored file again. Its result replaces the existing one."""
    if not await services.media_files.requeue(file_id, requeue.to):
        raise HTTPException(409, "The file is no longer finished or errored")
    services.pool.wake()
