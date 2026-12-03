"""Alerts: a sensor out of range or silent, and who gets told.

One rule (`wanted_alerts`) decides which alerts a sensor should have open,
from its newest reading. Ingest applies it at once for the sensor that just
reported; the checker applies it to every active sensor on a timer (that is
how silence is noticed, and it repairs anything ingest missed).

Who is told, and when, is decided by app/service/alerts/escalation.py. Every
message sent is recorded in alert_notification.
"""

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

import jwt
from sqlalchemy import (
    DateTime,
    Float,
    Select,
    and_,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models.model import (
    Alert,
    AlertKind,
    AlertNote,
    AlertNotification,
    NotificationPurpose,
    QuietWindow,
    Room,
    RoomContact,
    Sensor,
    SensorReading,
    SystemStatus,
    UserAccount,
)
from app.service import audit
from app.service.alerts.escalation import Policy, Recipient, next_action
from app.service.alerts.notifier import Notifier
from app.service.errors import InvalidRequestError, NotFoundError
from app.service.rules import (
    Rules,
    excursion,
    is_back_in_range,
    is_out_of_range,
    is_stale,
    site_zone,
    unit_for,
    window_is_active,
)
from app.service.sensors.state import SensorState, rules_for, sensor_states

logger = logging.getLogger(__name__)


# --- Pure rules ----------------------------------------------------------------


def wanted_alerts(
    latest_value: float | None,
    last_seen: datetime,
    now: datetime,
    rules: Rules,
    range_alert_open: bool = False,
) -> set[AlertKind]:
    """Which alerts should be open for a sensor right now.

    last_seen: when the newest reading arrived, or when the sensor became
    active if it hasn't reported since (a grace period for new sensors).
    A silent sensor keeps its range alert: the last thing it said was bad.
    An open range alert stays open until the value is clearly back in range
    (hysteresis), so a sensor hovering at the edge raises one alert.
    """
    wanted: set[AlertKind] = set()
    if is_stale(last_seen, now, rules):
        wanted.add(AlertKind.SENSOR_SILENT)
    if latest_value is not None:
        if range_alert_open:
            still_bad = not is_back_in_range(latest_value, rules)
        else:
            still_bad = is_out_of_range(latest_value, rules)
        if still_bad:
            wanted.add(AlertKind.OUT_OF_RANGE)
    return wanted


_INTRO = {
    NotificationPurpose.ALERT: "",
    NotificationPurpose.ESCALATION: "ESCALATED, nobody has acknowledged yet. ",
    NotificationPurpose.REMINDER: "REMINDER, still open. ",
    NotificationPurpose.RESOLVED: "RESOLVED. ",
}


def alert_message(
    alert: Alert,
    room: Room,
    sensor_type: str,
    rules: Rules,
    purpose: NotificationPurpose,
    ack_url: str | None,
) -> str:
    where = f"Room {room.room_number} ({room.name}), sensor {alert.sensor_id}"
    unit = unit_for(sensor_type)
    if alert.kind == AlertKind.OUT_OF_RANGE:
        what = (
            f"read {alert.temperature} {unit}".rstrip()
            + f", outside the safe range ({rules.describe(unit)})"
        )
    else:
        what = f"sent no reading for more than {settings.STALE_AFTER_MINUTES} minutes"
    since = f"{alert.opened_at:%Y-%m-%d %H:%M %Z}"
    text = f"{_INTRO[purpose]}{where} {what} (since {since}, alert #{alert.id})."
    if purpose == NotificationPurpose.RESOLVED and alert.resolved_at:
        text += f" Back to normal at {alert.resolved_at:%Y-%m-%d %H:%M %Z}."
        if alert.worst_value is not None:
            text += (
                f" Worst value {alert.worst_value} {unit},"
                f" {alert.degree_minutes} {unit}-minutes outside the range."
            )
    if ack_url:
        text += f" Acknowledge: {ack_url}"
    return text


# --- Acknowledge links ---------------------------------------------------------------

_ACK_PURPOSE = "alert-ack"


def create_ack_token(alert_id: int, contact: str, now: datetime) -> str:
    payload = {
        "purpose": _ACK_PURPOSE,
        "alert": alert_id,
        "contact": contact,
        "iat": now,
        "exp": now + timedelta(hours=settings.ACK_LINK_EXPIRE_HOURS),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


def read_ack_token(token: str) -> tuple[int, str]:
    """(alert id, contact) from a valid link token, or InvalidRequestError."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=["HS256"],
            options={"require": ["exp", "alert", "contact", "purpose"]},
        )
    except jwt.InvalidTokenError as e:
        raise InvalidRequestError("This acknowledge link is invalid or expired") from e
    # A login token is signed with the same secret: check what this one is for.
    if payload["purpose"] != _ACK_PURPOSE:
        raise InvalidRequestError("This acknowledge link is invalid or expired")
    return int(payload["alert"]), str(payload["contact"])


def ack_url(alert_id: int, contact: str, now: datetime) -> str:
    token = create_ack_token(alert_id, contact, now)
    return f"{settings.PUBLIC_BASE_URL.rstrip('/')}/api/v1/alerts/ack/{token}"


# --- Opening and resolving -----------------------------------------------------


async def _open_alert(
    session: AsyncSession, state: SensorState, kind: AlertKind, now: datetime
) -> None:
    reading = state.reading_since_active
    from_reading = kind == AlertKind.OUT_OF_RANGE and reading is not None
    temperature = reading.temperature if from_reading and reading else None
    # An excursion starts with the reading that showed it, not when we
    # happened to check; the alert delay is measured from there too.
    opened_at = reading.received_at if from_reading and reading else now
    # Only while the sensor is still active. FOR SHARE waits for a running
    # deactivation (which holds FOR UPDATE) and then sees its result, so an
    # alert can't be opened just after the sensor was taken out of service.
    still_active = (
        select(
            Sensor.sensor_id,
            Sensor.room_number,
            literal(kind.value),
            literal(temperature, Float),
            literal(opened_at, DateTime(timezone=True)),
        )
        .where(
            Sensor.sensor_id == state.sensor.sensor_id,
            Sensor.deactivated_at.is_(None),
        )
        .with_for_update(read=True)
    )
    # The partial unique index allows one open alert per sensor and kind, so
    # this is a no-op if it is already open (even if two requests race).
    stmt = (
        insert(Alert)
        .from_select(
            ["sensor_id", "room_number", "kind", "temperature", "opened_at"],
            still_active,
        )
        .on_conflict_do_nothing(
            index_elements=["sensor_id", "kind"],
            index_where=Alert.resolved_at.is_(None),
        )
        .returning(Alert.id)
    )
    alert_id = await session.scalar(stmt)
    if alert_id is not None:
        logger.warning(
            "opened alert id=%s %s sensor=%s room=%s",
            alert_id,
            kind,
            state.sensor.sensor_id,
            state.room.room_number,
        )


async def resolve_alerts(
    session: AsyncSession, sensor_id: str, kinds: Sequence[AlertKind], now: datetime
) -> None:
    """Close the sensor's open alerts of these kinds, with an excursion
    summary for out-of-range ones."""
    if not kinds:
        return
    result = await session.execute(
        update(Alert)
        .where(
            Alert.sensor_id == sensor_id,
            Alert.kind.in_(kinds),
            Alert.resolved_at.is_(None),
        )
        .values(resolved_at=now)
        .returning(Alert.id, Alert.kind, Alert.opened_at)
    )
    for alert_id, kind, opened_at in result.all():
        logger.info("resolved alert id=%s %s sensor=%s", alert_id, kind, sensor_id)
        if kind == AlertKind.OUT_OF_RANGE:
            await _summarise_excursion(session, alert_id, sensor_id, opened_at, now)


async def excursion_readings(
    session: AsyncSession, sensor_id: str, start: datetime, end: datetime
) -> list[tuple[datetime, float]]:
    rows = await session.execute(
        select(SensorReading.received_at, SensorReading.temperature)
        .where(
            SensorReading.sensor_id == sensor_id,
            SensorReading.received_at >= start,
            SensorReading.received_at <= end,
        )
        .order_by(SensorReading.received_at)
    )
    return [(at, value) for at, value in rows.all()]


async def _summarise_excursion(
    session: AsyncSession,
    alert_id: int,
    sensor_id: str,
    opened_at: datetime,
    now: datetime,
) -> None:
    sensor = await session.get(Sensor, sensor_id)
    room = await session.get(Room, sensor.room_number) if sensor else None
    if sensor is None or room is None:
        return
    rules = await rules_for(session, sensor, room)
    summary = excursion(
        await excursion_readings(session, sensor_id, opened_at, now), now, rules
    )
    await session.execute(
        update(Alert)
        .where(Alert.id == alert_id)
        .values(worst_value=summary.worst_value, degree_minutes=summary.degree_minutes)
    )


async def apply_rules(session: AsyncSession, state: SensorState, now: datetime) -> None:
    """Open the alerts the sensor should have, and resolve the others."""
    reading = state.reading_since_active
    wanted = wanted_alerts(
        reading.temperature if reading else None,
        state.last_seen,
        now,
        state.rules,
        range_alert_open=AlertKind.OUT_OF_RANGE in state.open_alerts,
    )
    for kind in wanted:
        await _open_alert(session, state, kind, now)
    await resolve_alerts(
        session, state.sensor.sensor_id, [k for k in AlertKind if k not in wanted], now
    )


# --- Telling people ------------------------------------------------------------


def _possibly_due() -> Select[int]:
    """Alerts that may need a message (next_action has the final say): every
    open one, and resolved ones whose contacts haven't heard it's over."""
    return select(Alert.id).where(
        or_(
            Alert.resolved_at.is_(None),
            and_(
                Alert.first_notified_at.is_not(None),
                Alert.resolution_notified_at.is_(None),
            ),
        )
    )


async def send_due_notifications(
    session: AsyncSession,
    notifier: Notifier,
    now: datetime,
    sensor_id: str | None = None,
) -> int:
    """Send every message that is due; returns how many alerts got one.

    One alert at a time, each in its own transaction: the row is locked while
    its messages go out (so ingest and the checker never both send them), and
    a failed send is rolled back and tried again on the next run.
    """
    stmt = _possibly_due().order_by(Alert.id)
    if sensor_id is not None:
        stmt = stmt.where(Alert.sensor_id == sensor_id)
    alert_ids = list((await session.scalars(stmt)).all())
    await session.commit()

    sent = 0
    for alert_id in alert_ids:
        try:
            if await _notify_one(session, notifier, alert_id, now):
                sent += 1
        except Exception:
            await session.rollback()
            logger.exception("sending alert id=%s failed; will retry", alert_id)
            await count_send_failure(session)
    return sent


async def count_send_failure(session: AsyncSession) -> None:
    """For /metrics. Never let counting break the caller."""
    try:
        await session.execute(
            insert(SystemStatus)
            .values(id=1, send_failures_total=1)
            .on_conflict_do_update(
                index_elements=["id"],
                set_={"send_failures_total": SystemStatus.send_failures_total + 1},
            )
        )
        await session.commit()
    except Exception:
        await session.rollback()
        logger.exception("could not count a send failure")


async def _told_so_far(session: AsyncSession, alert_id: int) -> list[Recipient]:
    rows = await session.execute(
        select(AlertNotification.room_contact_id, AlertNotification.contact)
        .where(
            AlertNotification.alert_id == alert_id,
            AlertNotification.purpose.in_(
                [NotificationPurpose.ALERT, NotificationPurpose.ESCALATION]
            ),
        )
        .group_by(AlertNotification.room_contact_id, AlertNotification.contact)
        .order_by(func.min(AlertNotification.id))
    )
    return [Recipient(contact_id, address) for contact_id, address in rows.all()]


async def room_contacts(session: AsyncSession, room_number: int) -> list[RoomContact]:
    result = await session.scalars(
        select(RoomContact)
        .where(RoomContact.room_number == room_number, RoomContact.removed_at.is_(None))
        .order_by(RoomContact.position)
    )
    return list(result.all())


async def is_muted(session: AsyncSession, alert: Alert, now: datetime) -> bool:
    windows = await session.scalars(
        select(QuietWindow).where(
            QuietWindow.room_number == alert.room_number,
            QuietWindow.removed_at.is_(None),
            QuietWindow.start_at <= now,
            or_(
                QuietWindow.sensor_id.is_(None),
                QuietWindow.sensor_id == alert.sensor_id,
            ),
        )
    )
    return any(
        window_is_active(w.start_at, w.end_at, w.repeat_daily, now)
        for w in windows.all()
    )


def _policy(alert: Alert, room: Room) -> Policy:
    delay = room.alert_delay_minutes if alert.kind == AlertKind.OUT_OF_RANGE else 0
    return Policy(
        notify_after=timedelta(minutes=delay),
        escalate_after=timedelta(minutes=settings.ESCALATE_AFTER_MINUTES),
        remind_every=timedelta(minutes=settings.REMINDER_INTERVAL_MINUTES),
    )


async def _notify_one(
    session: AsyncSession, notifier: Notifier, alert_id: int, now: datetime
) -> bool:
    alert = await session.scalar(
        select(Alert)
        .where(Alert.id == alert_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    if alert is None:  # someone else is on it
        await session.commit()
        return False

    room = await session.get(Room, alert.room_number)
    sensor = await session.get(Sensor, alert.sensor_id)
    assert room is not None and sensor is not None  # foreign keys
    action = next_action(
        alert,
        await room_contacts(session, room.room_number),
        await _told_so_far(session, alert.id),
        now,
        _policy(alert, room),
        site_zone(),
        muted=await is_muted(session, alert, now),
    )
    if action is None:
        await session.commit()
        return False

    rules = await rules_for(session, sensor, room)
    for recipient in action.recipients:
        link = (
            ack_url(alert.id, recipient.address, now)
            if alert.acknowledged_at is None and alert.resolved_at is None
            else None
        )
        message = alert_message(
            alert, room, sensor.type_of_sensor, rules, action.purpose, link
        )
        await notifier.send(recipient.address, message)
        session.add(
            AlertNotification(
                alert_id=alert.id,
                purpose=action.purpose,
                room_contact_id=recipient.room_contact_id,
                contact=recipient.address,
                message=message,
                sent_at=now,
            )
        )

    match action.purpose:
        case NotificationPurpose.ALERT:
            alert.first_notified_at = alert.last_escalated_at = now
        case NotificationPurpose.ESCALATION:
            alert.last_escalated_at = now
        case NotificationPurpose.REMINDER:
            alert.last_reminder_at = now
        case NotificationPurpose.RESOLVED:
            alert.resolution_notified_at = now
    await session.commit()
    logger.info(
        "sent %s for alert id=%s to %s",
        action.purpose,
        alert.id,
        ", ".join(r.address for r in action.recipients),
    )
    return True


# --- Entry points ----------------------------------------------------------------


async def check_sensor(
    session: AsyncSession, sensor_id: str, notifier: Notifier, now: datetime
) -> None:
    """After a reading arrives: update this sensor's alerts and tell people."""
    states = await sensor_states(session, sensor_id=sensor_id)
    if not states:  # deactivated between the key check and now
        return
    await apply_rules(session, states[0], now)
    await session.commit()
    await send_due_notifications(session, notifier, now, sensor_id)


async def check_all(session: AsyncSession, notifier: Notifier, now: datetime) -> int:
    """One checker run: every active sensor, then every due message."""
    for state in await sensor_states(session):
        await apply_rules(session, state, now)
    await session.commit()
    return await send_due_notifications(session, notifier, now)


# --- People acting on alerts ---------------------------------------------------------


async def list_alerts(session: AsyncSession, open_only: bool) -> list[Alert]:
    stmt = select(Alert).order_by(Alert.opened_at.desc(), Alert.id.desc())
    if open_only:
        stmt = stmt.where(Alert.resolved_at.is_(None))
    return list((await session.scalars(stmt)).all())


async def _alert_for_update(session: AsyncSession, alert_id: int) -> Alert:
    alert = await session.get(Alert, alert_id, with_for_update=True)
    if alert is None:
        raise NotFoundError(f"Alert {alert_id} not found")
    return alert


async def acknowledge(
    session: AsyncSession, alert_id: int, user: UserAccount, now: datetime
) -> Alert:
    """Someone is dealing with it: stops escalation to the next contact."""
    alert = await _alert_for_update(session, alert_id)
    if alert.acknowledged_at is None:  # the first acknowledgement is kept
        alert.acknowledged_at = now
        alert.acknowledged_by = user.id
        audit.record(
            session,
            actor=user,
            action="alert.acknowledge",
            target_type="alert",
            target_id=alert.id,
            at=now,
        )
    await session.commit()
    return alert


async def acknowledge_by_link(
    session: AsyncSession, token: str, now: datetime
) -> Alert:
    """A contact clicked the link in their message."""
    alert_id, contact = read_ack_token(token)
    alert = await _alert_for_update(session, alert_id)
    if alert.acknowledged_at is None:
        alert.acknowledged_at = now
        alert.acknowledged_by_contact = contact
        audit.record(
            session,
            actor=None,
            actor_label=contact,
            action="alert.acknowledge_by_link",
            target_type="alert",
            target_id=alert.id,
            at=now,
        )
    await session.commit()
    return alert


async def notifications_for(
    session: AsyncSession, alert_id: int
) -> list[AlertNotification]:
    result = await session.scalars(
        select(AlertNotification)
        .where(AlertNotification.alert_id == alert_id)
        .order_by(AlertNotification.sent_at, AlertNotification.id)
    )
    return list(result.all())


async def add_note(
    session: AsyncSession, alert_id: int, user: UserAccount, text: str, now: datetime
) -> AlertNote:
    if await session.get(Alert, alert_id) is None:
        raise NotFoundError(f"Alert {alert_id} not found")
    note = AlertNote(alert_id=alert_id, author_id=user.id, text=text, created_at=now)
    session.add(note)
    await session.flush()
    audit.record(
        session,
        actor=user,
        action="alert.note",
        target_type="alert",
        target_id=alert_id,
        details={"note_id": note.id},
        at=now,
    )
    await session.commit()
    return note


async def notes_for(session: AsyncSession, alert_ids: Sequence[int]) -> list[AlertNote]:
    result = await session.scalars(
        select(AlertNote)
        .where(AlertNote.alert_id.in_(alert_ids))
        .order_by(AlertNote.created_at, AlertNote.id)
    )
    return list(result.all())
