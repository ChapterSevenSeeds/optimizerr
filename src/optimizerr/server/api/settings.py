from __future__ import annotations

from fastapi import APIRouter, Depends

from optimizerr.db import DatabaseManager
from optimizerr.db.models import AppSettings
from optimizerr.server.dependencies import get_db, get_orchestrator
from optimizerr.server.orchestrator import Orchestrator
from optimizerr.shared.models import SettingsContract, StatsResponseContract

router = APIRouter(prefix="/api")


@router.get(
    "/stats",
    operation_id="getStats",
    summary="Get the current queue, jobs, workers and transfer settings",
    response_model=StatsResponseContract,
)
async def get_stats(
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> StatsResponseContract:
    return await orchestrator.build_stats()


@router.get(
    "/settings",
    operation_id="getSettings",
    response_model=SettingsContract,
)
async def get_settings(db: DatabaseManager = Depends(get_db)) -> SettingsContract:
    async with db.session() as session:
        row = await session.get(AppSettings, 1)
        return SettingsContract(
            transfer_limit_kbps=row.transfer_limit_kbps if row else 20000
        )


@router.put(
    "/settings",
    operation_id="updateSettings",
    response_model=SettingsContract,
)
async def update_settings(
    payload: SettingsContract,
    db: DatabaseManager = Depends(get_db),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> SettingsContract:
    async with db.session() as session:
        row = await session.get(AppSettings, 1)
        if row is None:
            row = AppSettings(id=1, transfer_limit_kbps=payload.transfer_limit_kbps)
            session.add(row)
        else:
            row.transfer_limit_kbps = payload.transfer_limit_kbps
        await session.commit()
    await orchestrator.limiter.set_limit_kbps(payload.transfer_limit_kbps)
    orchestrator.touch()
    return SettingsContract(
        transfer_limit_kbps=orchestrator.limiter.limit_kbps
    )
