from __future__ import annotations

import asyncio
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Response

from optimizerr.server.dependencies import get_orchestrator
from optimizerr.server.filesystem import (
    library_root_available,
    output_root_available,
    write_output_marker,
)
from optimizerr.server.orchestrator import LibraryNameConflict, Orchestrator
from optimizerr.shared.models import (
    LibraryContract,
    LibraryCreate,
    OutputDirectoryContract,
    OutputDirectoryUpdate,
)

router = APIRouter(prefix="/api")

_INVALID_NAME_CHARS = set('<>:"/\\|?*')


def _check_directory(raw: str, label: str, *, writable: bool = False) -> Path:
    value = raw.strip()
    if not value:
        raise HTTPException(status_code=422, detail=f"{label} must not be empty")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise HTTPException(
            status_code=422, detail=f"{label} must be an absolute path: {value}"
        )
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise HTTPException(
            status_code=422, detail=f"{label} could not be resolved: {exc}"
        ) from exc
    if not resolved.is_dir():
        raise HTTPException(
            status_code=422, detail=f"{label} is not an existing directory: {value}"
        )
    if not os.access(resolved, os.R_OK | os.X_OK):
        raise HTTPException(status_code=422, detail=f"{label} is not readable: {value}")
    if writable and not os.access(resolved, os.W_OK | os.X_OK):
        raise HTTPException(status_code=422, detail=f"{label} is not writable: {value}")
    return resolved


def _validate_library_name(raw: str | None, resolved: Path) -> str:
    name = (raw or "").strip() or resolved.name
    if not name:
        raise HTTPException(
            status_code=422, detail="Library name is required for this path"
        )
    if (
        name in (".", "..")
        or name.endswith((" ", "."))
        or any(ch in _INVALID_NAME_CHARS or ord(ch) < 32 for ch in name)
    ):
        raise HTTPException(
            status_code=422,
            detail=f"Library name is not valid as a folder name: {name}",
        )
    return name


def _overlaps(a: Path, b: Path) -> bool:
    return a == b or a.is_relative_to(b) or b.is_relative_to(a)


def _library_contract(info_id: int, name: str, path: Path, available: bool) -> LibraryContract:
    return LibraryContract(
        id=info_id, name=name, path=str(path), available=available
    )


@router.get(
    "/libraries",
    operation_id="listLibraries",
    response_model=list[LibraryContract],
)
async def list_libraries(
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> list[LibraryContract]:
    contracts: list[LibraryContract] = []
    for info in sorted(orchestrator.storage.libraries.values(), key=lambda item: item.id):
        available = await asyncio.to_thread(library_root_available, info.path)
        contracts.append(_library_contract(info.id, info.name, info.path, available))
    return contracts


@router.post(
    "/libraries",
    operation_id="createLibrary",
    response_model=LibraryContract,
    status_code=201,
)
async def create_library(
    payload: LibraryCreate,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> LibraryContract:
    resolved = _check_directory(payload.path, "Library path")
    name = _validate_library_name(payload.name, resolved)
    existing = list(orchestrator.storage.libraries.values())
    if any(info.name.casefold() == name.casefold() for info in existing):
        raise HTTPException(
            status_code=422, detail=f"A library named '{name}' already exists"
        )
    for info in existing:
        if _overlaps(resolved, info.path):
            raise HTTPException(
                status_code=422,
                detail=f"Library path overlaps library '{info.name}'",
            )
    output_dir = orchestrator.storage.output_dir
    if output_dir is not None and _overlaps(resolved, output_dir):
        raise HTTPException(
            status_code=422,
            detail="Library path must not overlap the output directory",
        )
    try:
        info = await orchestrator.add_library(name, resolved)
    except LibraryNameConflict:
        raise HTTPException(
            status_code=422, detail=f"A library named '{name}' already exists"
        ) from None
    return _library_contract(info.id, info.name, info.path, True)


@router.delete(
    "/libraries/{library_id}",
    operation_id="deleteLibrary",
    status_code=204,
)
async def delete_library(
    library_id: int,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> Response:
    if not await orchestrator.remove_library(library_id):
        raise HTTPException(status_code=404, detail="Library not found")
    return Response(status_code=204)


@router.get(
    "/output-directory",
    operation_id="getOutputDirectory",
    response_model=OutputDirectoryContract,
)
async def get_output_directory(
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> OutputDirectoryContract:
    path = orchestrator.storage.output_dir
    available = await asyncio.to_thread(output_root_available, path)
    return OutputDirectoryContract(
        path=str(path) if path is not None else None,
        configured=path is not None,
        available=available,
    )


@router.put(
    "/output-directory",
    operation_id="updateOutputDirectory",
    response_model=OutputDirectoryContract,
)
async def update_output_directory(
    payload: OutputDirectoryUpdate,
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> OutputDirectoryContract:
    resolved = _check_directory(payload.path, "Output directory", writable=True)
    for info in orchestrator.storage.libraries.values():
        if _overlaps(resolved, info.path):
            raise HTTPException(
                status_code=422,
                detail=f"Output directory must not overlap library '{info.name}'",
            )
    current = orchestrator.storage.output_dir
    if current is not None and current == resolved:
        if not await asyncio.to_thread(output_root_available, resolved):
            try:
                await asyncio.to_thread(write_output_marker, resolved)
            except OSError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"Could not write to output directory: {exc}",
                ) from exc
    else:
        try:
            await orchestrator.set_output_dir(resolved)
        except OSError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"Could not write to output directory: {exc}",
            ) from exc
    available = await asyncio.to_thread(output_root_available, resolved)
    return OutputDirectoryContract(
        path=str(resolved), configured=True, available=available
    )
