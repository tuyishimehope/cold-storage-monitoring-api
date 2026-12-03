"""Alerts: a sensor out of range or silent, and who gets told.

One rule (`wanted_alerts`) decides which alerts a sensor should have open,
from its newest reading. Ingest applies it at once for the sensor that just
reported; the checker applies it to every active sensor on a timer (that
is how silence is noticed, and it repairs anything ingest missed).

Telling people: the room's primary contact first. If nobody acknowledges
within ESCALATE_AFTER_MINUTES, the backup contact too. Every message sent is
recorded in alert_notification.
"""

import logging
from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import DateTime, Float, Select, and_, literal, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models.model import (
    Alert,
    AlertKind,
    AlertNotification,
    ContactRole,
    Room,
    Sensor,
    UserAccount,
)
from app.service.alerts.notifier import Notifier
from app.service.errors import NotFoundError
from app.service.rules import Rules, is_back_in_range, is_out_of_range, is_stale
from app.service.sensors.state import SensorState, sensor_states

logger = logging.getLogger(__name__)


# --- Pure rules ----------------------------------------------------------------


def wanted_alerts(
    latest_temperature: float | None,
    last_seen: datetime,
    now: datetime,
    rules: Rules,
    range_alert_open: bool = False,
) -> set[AlertKind]:
    """Which alerts should be open for a sensor right now.

    last_seen: when the newest reading arrived, or when the sensor was
    registered if it never reported (so a new sensor gets a grace period).
    A silent sensor keeps its range alert: the last thing it said was bad.
    An open range alert stays open until the temperature is clearly back in
    range (hysteresis), so a sensor hovering at the edge raises one alert.
    """
    wanted: set[AlertKind] = set()
    if is_stale(last_seen, now, rules):
        wanted.add(AlertKind.SENSOR_SILENT)
    if latest_temperature is not None:
        if range_alert_open:
            still_bad = not is_back_in_range(latest_temperature, rules)
        else:
            still_bad = is_out_of_range(latest_temperature, rules)
        if still_bad:
            wanted.add(AlertKind.OUT_OF_RANGE)
    return wanted


def due_contact(
    alert: Alert, now: datetime, escalate_after: timedelta
) -> ContactRole | None:
    """Who should be told about this alert now, if anyone."""
    if alert.resolved_at is not None:
        return None
    if alert.primary_notified_at is None:
        return ContactRole.PRIMARY
    if (
        alert.acknowledged_at is None
        and alert.backup_notified_at is None
        and now - alert.primary_notified_at >= escalate_after
    ):
        return ContactRole.BACKUP
    return None


def alert_message(alert: Alert, room: Room, role: ContactRole) -> str:
    where = f"Room {room.room_number} ({room.name}), sensor {alert.sensor_id}"
    if alert.kind == AlertKind.OUT_OF_RANGE:
        what = (
            f"reads {alert.temperature} °C, outside the safe range "
            f"{room.min_c}–{room.max_c} °C"
        )
    else:
        what = (
            f"has sent no reading for more than {settings.STALE_AFTER_MINUTES} minutes"
        )
    since = f"{alert.opened_at:%Y-%m-%d %H:%M %Z}"
    text = f"{where} {what} (since {since}, alert #{alert.id})."
    if role == ContactRole.BACKUP:
        text = "ESCALATED, primary contact has not acknowledged. " + text
    return text


# --- Opening and resolving -----------------------------------------------------


async def _open_alert(
    session: AsyncSession, state: SensorState, kind: AlertKind, now: datetime
) -> None:
    reading = state.reading_since_active
    temperature = (
        reading.temperature
        if kind == AlertKind.OUT_OF_RANGE and reading is not None
        else None
    )
    # Only while the sensor is still active. FOR SHARE waits for a running
    # deactivation (which holds FOR UPDATE) and then sees its result, so an
    # alert can't be opened just after the sensor was taken out of service.
    still_active = (
        select(
            Sensor.sensor_id,
            Sensor.room_number,
            literal(kind.value),
            literal(temperature, Float),
            literal(now, DateTime(timezone=True)),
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
        .returning(Alert.id, Alert.kind)
    )
    for alert_id, kind in result.all():
        logger.info("resolved alert id=%s %s sensor=%s", alert_id, kind, sensor_id)


async def apply_rules(session: AsyncSession, state: SensorState, now: datetime) -> None:
    """Open the alerts the sensor should have, and resolve the others."""
    rules = Rules.for_room(state.room)
    reading = state.reading_since_active
    latest_temp = reading.temperature if reading else None
    wanted = wanted_alerts(
        latest_temp,
        state.last_seen,
        now,
        rules,
        range_alert_open=AlertKind.OUT_OF_RANGE in state.open_alerts,
    )
    for kind in wanted:
        await _open_alert(session, state, kind, now)
    await resolve_alerts(
        session, state.sensor.sensor_id, [k for k in AlertKind if k not in wanted], now
    )


# --- Telling people ------------------------------------------------------------


def _possibly_due(now: datetime, escalate_after: timedelta) -> Select[int]:
    """Ids of alerts that may need a message (due_contact has the final say)."""
    return select(Alert.id).where(
        Alert.resolved_at.is_(None),
        or_(
            Alert.primary_notified_at.is_(None),
            and_(
                Alert.acknowledged_at.is_(None),
                Alert.backup_notified_at.is_(None),
                Alert.primary_notified_at <= now - escalate_after,
            ),
        ),
    )


async def send_due_notifications(
    session: AsyncSession,
    notifier: Notifier,
    now: datetime,
    sensor_id: str | None = None,
) -> int:
    """Send every message that is due; returns how many were sent.

    One alert at a time, each in its own transaction: the row is locked while
    its message goes out (so ingest and the checker never both send it), and
    a failed send is rolled back and tried again on the next run.
    """
    escalate_after = timedelta(minutes=settings.ESCALATE_AFTER_MINUTES)
    stmt = _possibly_due(now, escalate_after).order_by(Alert.id)
    if sensor_id is not None:
        stmt = stmt.where(Alert.sensor_id == sensor_id)
    alert_ids = list((await session.scalars(stmt)).all())
    await session.commit()

    sent = 0
    for alert_id in alert_ids:
        try:
            if await _notify_one(session, notifier, alert_id, now, escalate_after):
                sent += 1
        except Exception:
            await session.rollback()
            logger.exception("sending alert id=%s failed; will retry", alert_id)
    return sent


async def _notify_one(
    session: AsyncSession,
    notifier: Notifier,
    alert_id: int,
    now: datetime,
    escalate_after: timedelta,
) -> bool:
    alert = await session.scalar(
        select(Alert)
        .where(Alert.id == alert_id)
        .with_for_update(skip_locked=True)
        .execution_options(populate_existing=True)
    )
    role = due_contact(alert, now, escalate_after) if alert else None
    if alert is None or role is None:
        await session.commit()  # someone else has it, or it is no longer due
        return False

    room = await session.get(Room, alert.room_number)
    assert room is not None  # foreign key
    contact = (
        room.primary_contact if role == ContactRole.PRIMARY else room.backup_contact
    )
    message = alert_message(alert, room, role)

    await notifier.send(contact, message)

    if role == ContactRole.PRIMARY:
        alert.primary_notified_at = now
    else:
        alert.backup_notified_at = now
    session.add(
        AlertNotification(
            alert_id=alert.id,
            contact_role=role,
            contact=contact,
            message=message,
            sent_at=now,
        )
    )
    await session.commit()
    logger.info("notified %s contact for alert id=%s", role, alert.id)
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
    """One checker run: every registered sensor, then every due message."""
    for state in await sensor_states(session):
        await apply_rules(session, state, now)
    await session.commit()
    return await send_due_notifications(session, notifier, now)


# --- Admin -------------------------------------------------------------------------


async def list_alerts(session: AsyncSession, open_only: bool) -> list[Alert]:
    stmt = select(Alert).order_by(Alert.opened_at.desc(), Alert.id.desc())
    if open_only:
        stmt = stmt.where(Alert.resolved_at.is_(None))
    return list((await session.scalars(stmt)).all())


async def acknowledge(
    session: AsyncSession, alert_id: int, user: UserAccount, now: datetime
) -> Alert:
    """Someone is dealing with it: stops escalation to the backup contact."""
    alert = await session.get(Alert, alert_id, with_for_update=True)
    if alert is None:
        raise NotFoundError(f"Alert {alert_id} not found")
    if alert.acknowledged_at is None:  # the first acknowledgement is kept
        alert.acknowledged_at = now
        alert.acknowledged_by = user.id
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
