from __future__ import annotations

import asyncio

from fastapi import APIRouter
from pydantic import BaseModel, Field

from optimizerr.db import AppSettings
from optimizerr.server.services import ServicesDep

router = APIRouter()


class SettingsInput(BaseModel):
    transfer_limit_kbps: int = Field(ge=0)


class SettingsInfo(BaseModel):
    transfer_limit_kbps: int
    output_dir: str
    output_dir_available: bool


@router.get("/settings")
async def get_settings(services: ServicesDep) -> SettingsInfo:
    output_dir = services.settings.output_dir
    return SettingsInfo(
        transfer_limit_kbps=services.limiter.limit_kbps,
        output_dir=str(output_dir),
        output_dir_available=await asyncio.to_thread(output_dir.is_dir),
    )


@router.put("/settings")
async def update_settings(settings_input: SettingsInput, services: ServicesDep) -> SettingsInfo:
    async with services.db.session() as session:
        app_settings = await session.get_one(AppSettings, 1)
        app_settings.transfer_limit_kbps = settings_input.transfer_limit_kbps
        await session.commit()
    await services.limiter.set_limit_kbps(settings_input.transfer_limit_kbps)
    return await get_settings(services)
