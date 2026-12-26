from __future__ import annotations

import apprise
from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import select

from optimizerr.db import DatabaseManager
from optimizerr.db.models import NotificationTarget
from optimizerr.server.dependencies import get_db, get_notifications
from optimizerr.server.notifications import NotificationService, mask_apprise_url
from optimizerr.shared.models import (
    NotificationContract,
    NotificationCreate,
    NotificationTestResult,
    NotificationUpdate,
)

router = APIRouter(prefix="/api")


def validate_apprise_url(url: str) -> str:
    normalized = url.strip()
    probe = apprise.Apprise()
    if not normalized or not probe.add(normalized):
        raise HTTPException(status_code=422, detail="Invalid Apprise notification URL")
    return normalized


def notification_contract(target: NotificationTarget) -> NotificationContract:
    return NotificationContract(
        id=target.id,
        name=target.name,
        url_masked=mask_apprise_url(target.url),
        url_set=bool(target.url),
        enabled=target.enabled,
    )


@router.get(
    "/notifications",
    operation_id="listNotifications",
    response_model=list[NotificationContract],
)
async def list_notifications(
    db: DatabaseManager = Depends(get_db),
) -> list[NotificationContract]:
    async with db.session() as session:
        targets = (
            await session.execute(
                select(NotificationTarget).order_by(NotificationTarget.id)
            )
        ).scalars().all()
        return [notification_contract(target) for target in targets]


@router.post(
    "/notifications",
    operation_id="createNotification",
    response_model=NotificationContract,
    status_code=201,
)
async def create_notification(
    payload: NotificationCreate,
    db: DatabaseManager = Depends(get_db),
) -> NotificationContract:
    url = validate_apprise_url(payload.url)
    async with db.session() as session:
        target = NotificationTarget(
            name=payload.name.strip(),
            url=url,
            enabled=payload.enabled,
        )
        session.add(target)
        await session.commit()
        await session.refresh(target)
        return notification_contract(target)


@router.patch(
    "/notifications/{target_id}",
    operation_id="updateNotification",
    response_model=NotificationContract,
)
async def update_notification(
    target_id: int,
    payload: NotificationUpdate,
    db: DatabaseManager = Depends(get_db),
) -> NotificationContract:
    async with db.session() as session:
        target = await session.get(NotificationTarget, target_id)
        if target is None:
            raise HTTPException(
                status_code=404, detail="Notification target not found"
            )
        if payload.name is not None:
            target.name = payload.name.strip()
        if payload.url is not None and payload.url.strip():
            target.url = validate_apprise_url(payload.url)
        if payload.enabled is not None:
            target.enabled = payload.enabled
        await session.commit()
        return notification_contract(target)


@router.delete(
    "/notifications/{target_id}",
    operation_id="deleteNotification",
    status_code=204,
)
async def delete_notification(
    target_id: int,
    db: DatabaseManager = Depends(get_db),
) -> Response:
    async with db.session() as session:
        target = await session.get(NotificationTarget, target_id)
        if target is None:
            raise HTTPException(
                status_code=404, detail="Notification target not found"
            )
        await session.delete(target)
        await session.commit()
    return Response(status_code=204)


@router.post(
    "/notifications/{target_id}/test",
    operation_id="testNotification",
    response_model=NotificationTestResult,
)
async def test_notification(
    target_id: int,
    db: DatabaseManager = Depends(get_db),
    notifications: NotificationService = Depends(get_notifications),
) -> NotificationTestResult:
    async with db.session() as session:
        target = await session.get(NotificationTarget, target_id)
        if target is None:
            raise HTTPException(
                status_code=404, detail="Notification target not found"
            )
        url = target.url
    ok, message = await notifications.test_target(url)
    return NotificationTestResult(ok=ok, message=message)
