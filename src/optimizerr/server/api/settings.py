from __future__ import annotations

import asyncio

from fastapi import APIRouter
from pydantic import BaseModel, Field

from optimizerr.db import AppSettings
from optimizerr.server.services import ServicesDep

router = APIRouter()


class SettingsInput(BaseModel):
    transfer_limit_kbps: int = Field(ge=0)
    scan_interval_seconds: float = Field(gt=0)
    settle_seconds: float = Field(ge=0)
    start_workers_automatically: bool


class SettingsInfo(SettingsInput):
    workers_started: bool
    output_dir: str
    output_dir_available: bool


@router.get("/settings")
async def get_settings(services: ServicesDep) -> SettingsInfo:
    app_settings = await services.db.app_settings()
    output_dir = services.settings.output_dir
    return SettingsInfo(
        transfer_limit_kbps=app_settings.transfer_limit_kbps,
        scan_interval_seconds=app_settings.scan_interval_seconds,
        settle_seconds=app_settings.settle_seconds,
        start_workers_automatically=app_settings.start_workers_automatically,
        workers_started=services.pool.started,
        output_dir=str(output_dir),
        output_dir_available=await asyncio.to_thread(output_dir.is_dir),
    )


@router.put("/settings")
async def update_settings(settings_input: SettingsInput, services: ServicesDep) -> SettingsInfo:
    async with services.db.session() as session:
        app_settings = await session.get_one(AppSettings, 1)
        for name, value in settings_input.model_dump().items():
            setattr(app_settings, name, value)
        await session.commit()
    await services.limiter.set_limit_kbps(settings_input.transfer_limit_kbps)
    services.scanner.request_scan()  # Otherwise it still waits for the old interval.
    services.live.changed("settings")
    return await get_settings(services)
