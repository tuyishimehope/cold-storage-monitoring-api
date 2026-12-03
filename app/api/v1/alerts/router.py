import html
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import HTMLResponse

from app.api.v1.auth.dependency import AdminUser, require_admin
from app.db.dependency import SessionDep
from app.models.model import Alert, AlertNote, AlertNotification
from app.schemas.alerts import AlertNoteOut, AlertOut, NoteIn, NotificationOut
from app.service.alerts import service
from app.service.errors import InvalidRequestError, NotFoundError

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
    """Someone is on it: nobody further down the contact list will be told."""
    return await service.acknowledge(session, alert_id, user, datetime.now(UTC))


@ALERTS_ROUTER.get("/{alert_id}/notifications", response_model=list[NotificationOut])
async def list_notifications(
    alert_id: int, session: SessionDep
) -> list[AlertNotification]:
    """Who was told about the alert, when, and what they were told."""
    return await service.notifications_for(session, alert_id)


@ALERTS_ROUTER.post(
    "/{alert_id}/notes",
    status_code=status.HTTP_201_CREATED,
    response_model=AlertNoteOut,
)
async def add_note(
    alert_id: int, data: NoteIn, user: AdminUser, session: SessionDep
) -> AlertNote:
    """Record what was done ("goods moved to room 3"). Notes can't be edited."""
    return await service.add_note(session, alert_id, user, data.text, datetime.now(UTC))


@ALERTS_ROUTER.get("/{alert_id}/notes", response_model=list[AlertNoteOut])
async def list_notes(alert_id: int, session: SessionDep) -> list[AlertNote]:
    return await service.notes_for(session, [alert_id])


# --- Acknowledge from the link in a message (no login) ---------------------------

ACK_ROUTER = APIRouter(prefix="/api/v1/alerts/ack", tags=["alerts"])


def _page(title: str, body: str, code: int = 200) -> HTMLResponse:
    return HTMLResponse(
        f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:32rem;margin:3rem auto;
padding:0 1rem}}button{{font:inherit;padding:.6rem 1.2rem}}</style></head>
<body><h1>{html.escape(title)}</h1>{body}</body></html>""",
        status_code=code,
    )


@ACK_ROUTER.get("/{token}", response_class=HTMLResponse)
async def confirm_page(token: str, session: SessionDep) -> HTMLResponse:
    """Shows the alert and a button. Opening the link changes nothing, so
    mail scanners that follow links can't acknowledge by accident."""
    try:
        alert_id, contact = service.read_ack_token(token)
    except InvalidRequestError as e:
        return _page("Link not valid", f"<p>{html.escape(str(e))}.</p>", 400)
    alert = await session.get(Alert, alert_id)
    if alert is None:
        return _page("Alert not found", "<p>This alert no longer exists.</p>", 404)
    state = (
        "It is resolved."
        if alert.resolved_at
        else "It was already acknowledged."
        if alert.acknowledged_at
        else "It is open."
    )
    return _page(
        f"Alert #{alert.id}",
        f"<p>Room {alert.room_number}, sensor {html.escape(alert.sensor_id)}: "
        f"{html.escape(alert.kind.replace('_', ' '))} since "
        f"{alert.opened_at:%Y-%m-%d %H:%M %Z}. {state}</p>"
        f"<p>Acknowledging as <b>{html.escape(contact)}</b> tells everyone you "
        "are dealing with it and stops further escalation.</p>"
        '<form method="post"><button type="submit">Acknowledge</button></form>',
    )


@ACK_ROUTER.post("/{token}", response_class=HTMLResponse)
async def acknowledge_by_link(token: str, session: SessionDep) -> HTMLResponse:
    try:
        alert = await service.acknowledge_by_link(session, token, datetime.now(UTC))
    except InvalidRequestError as e:
        return _page("Link not valid", f"<p>{html.escape(str(e))}.</p>", 400)
    except NotFoundError:
        return _page("Alert not found", "<p>This alert no longer exists.</p>", 404)
    who = html.escape(alert.acknowledged_by_contact or "someone")
    return _page(
        "Acknowledged",
        f"<p>Alert #{alert.id} is acknowledged (by {who}). Thank you.</p>",
    )
