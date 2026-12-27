from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Response

from optimizerr.server.dependencies import get_orchestrator
from optimizerr.server.filesystem import library_root_available, output_root_available
from optimizerr.server.orchestrator import Orchestrator
from optimizerr.server.storage import StorageError
from optimizerr.shared.models import (
    LibraryContract,
    LibraryCreate,
    OutputDirectoryContract,
    OutputDirectoryUpdate,
)

router = APIRouter(prefix="/api")


def _library_contract(info_id: int, name: str, path: object, available: bool) -> LibraryContract:
    return LibraryContract(id=info_id, name=name, path=str(path), available=available)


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
    try:
        info = await orchestrator.add_library(payload.path, payload.name)
    except StorageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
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
    try:
        resolved = await orchestrator.set_output_dir(payload.path)
    except StorageError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    except OSError as exc:
        raise HTTPException(
            status_code=422, detail=f"Could not save output directory: {exc}"
        ) from None
    available = await asyncio.to_thread(output_root_available, resolved)
    return OutputDirectoryContract(
        path=str(resolved), configured=True, available=available
    )
