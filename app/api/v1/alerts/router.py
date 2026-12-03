from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.api.v1.auth.dependency import AdminUser, require_admin
from app.db.dependency import SessionDep
from app.models.model import Alert, AlertNotification
from app.schemas.alerts import AlertOut, NotificationOut
from app.service.alerts import service

ALERTS_ROUTER = APIRouter(
    prefix="/api/v1/alerts", tags=["alerts"], dependencies=[Depends(require_admin)]
)


@ALERTS_ROUTER.get("", response_model=list[AlertOut])
async def list_alerts(
    session: SessionDep, open_only: Annotated[bool, Query()] = True
) -> list[Alert]:
    return await service.list_alerts(session, open_only)


@ALERTS_ROUTER.post("/{alert_id}/acknowledge", response_model=AlertOut)
async def acknowledge_alert(
    alert_id: int, user: AdminUser, session: SessionDep
) -> Alert:
    """Someone is on it: the backup contact will not be called."""
    return await service.acknowledge(session, alert_id, user, datetime.now(UTC))


@ALERTS_ROUTER.get("/{alert_id}/notifications", response_model=list[NotificationOut])
async def list_notifications(
    alert_id: int, session: SessionDep
) -> list[AlertNotification]:
    """Who was told about the alert, when, and what they were told."""
    return await service.notifications_for(session, alert_id)
