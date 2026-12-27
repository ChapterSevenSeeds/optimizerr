from __future__ import annotations

import apprise
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from optimizerr.db import NotificationTarget
from optimizerr.server.notifications import mask_apprise_url
from optimizerr.server.services import ServicesDep

router = APIRouter()


class NotificationInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    # Omit it to keep the current URL when updating.
    url: str | None = None
    enabled: bool = True


class NotificationInfo(BaseModel):
    id: int
    name: str
    url_masked: str
    enabled: bool


class NotificationTestResult(BaseModel):
    ok: bool
    message: str


def to_info(target: NotificationTarget) -> NotificationInfo:
    return NotificationInfo(
        id=target.id,
        name=target.name,
        url_masked=mask_apprise_url(target.url),
        enabled=target.enabled,
    )


def require_valid_url(url: str | None) -> str:
    if not url or not apprise.Apprise().add(url):
        raise HTTPException(422, "Invalid Apprise notification URL")
    return url


@router.get("/notifications")
async def list_notifications(services: ServicesDep) -> list[NotificationInfo]:
    async with services.db.session() as session:
        targets = (await session.scalars(
            select(NotificationTarget).order_by(NotificationTarget.name)
        )).all()
    return [to_info(target) for target in targets]


@router.post("/notifications")
async def create_notification(
    notification_input: NotificationInput, services: ServicesDep
) -> NotificationInfo:
    target = NotificationTarget(
        name=notification_input.name,
        url=require_valid_url(notification_input.url),
        enabled=notification_input.enabled,
    )
    async with services.db.session() as session:
        session.add(target)
        await session.commit()
    return to_info(target)


@router.put("/notifications/{target_id}")
async def update_notification(
    target_id: int, notification_input: NotificationInput, services: ServicesDep
) -> NotificationInfo:
    async with services.db.session() as session:
        target = await session.get(NotificationTarget, target_id)
        if target is None:
            raise HTTPException(404, "Notification target not found")
        target.name = notification_input.name
        target.enabled = notification_input.enabled
        if notification_input.url:
            target.url = require_valid_url(notification_input.url)
        await session.commit()
    return to_info(target)


@router.delete("/notifications/{target_id}", status_code=204)
async def delete_notification(target_id: int, services: ServicesDep) -> None:
    async with services.db.session() as session:
        target = await session.get(NotificationTarget, target_id)
        if target is None:
            raise HTTPException(404, "Notification target not found")
        await session.delete(target)
        await session.commit()


@router.post("/notifications/{target_id}/test")
async def test_notification(target_id: int, services: ServicesDep) -> NotificationTestResult:
    async with services.db.session() as session:
        target = await session.get(NotificationTarget, target_id)
    if target is None:
        raise HTTPException(404, "Notification target not found")
    ok, message = await services.notifications.test_target(target.url)
    return NotificationTestResult(ok=ok, message=message)
