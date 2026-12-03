"""Alerts: a sensor out of range or silent, and who gets told.

One rule (`wanted_alerts`) decides which alerts a sensor should have open,
from its newest reading. Ingest applies it at once for the sensor that just
reported; the checker applies it to every registered sensor on a timer (that
is how silence is noticed, and it repairs anything ingest missed).

Telling people: the room's primary contact first. If nobody acknowledges
within ESCALATE_AFTER_MINUTES, the backup contact too. Every message sent is
recorded in alert_notification.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import Select, and_, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.config.settings import settings
from app.models.model import (
    Alert,
    AlertKind,
    AlertNotification,
    ContactRole,
    Room,
    Sensor,
    SensorReading,
    UserAccount,
)
from app.service.alerts.notifier import Notifier
from app.service.errors import NotFoundError
from app.service.rooms.service import Rules, is_out_of_range, is_stale

logger = logging.getLogger(__name__)


# --- Pure rules ----------------------------------------------------------------


def wanted_alerts(
    latest_temperature: float | None,
    last_seen: datetime,
    now: datetime,
    rules: Rules,
) -> set[AlertKind]:
    """Which alerts should be open for a sensor right now.

    last_seen: when the newest reading arrived, or when the sensor was
    registered if it never reported (so a new sensor gets a grace period).
    A silent sensor keeps its range alert: the last thing it said was bad.
    """
    wanted: set[AlertKind] = set()
    if is_stale(last_seen, now, rules):
        wanted.add(AlertKind.SENSOR_SILENT)
    if latest_temperature is not None and is_out_of_range(latest_temperature, rules):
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


@dataclass(frozen=True)
class SensorState:
    sensor: Sensor
    room: Room
    latest: SensorReading | None

    @property
    def last_seen(self) -> datetime:
        if self.latest is None:
            return self.sensor.created_at
        # A reading from before the sensor was registered doesn't count.
        return max(self.latest.received_at, self.sensor.created_at)


def _sensor_states_query() -> Select[Sensor, Room, SensorReading]:
    """Every registered sensor with its room and newest reading (or None).

    LATERAL ... LIMIT 1 reads one index entry per sensor, so the cost stays
    flat as history grows, and sensors that never reported still appear.
    """
    newest = (
        select(SensorReading)
        .where(SensorReading.sensor_id == Sensor.sensor_id)
        .order_by(SensorReading.received_at.desc())
        .limit(1)
        .lateral()
    )
    latest = aliased(SensorReading, newest)
    return (
        select(Sensor, Room, latest)
        .join(Room, Room.room_number == Sensor.room_number)
        .outerjoin(latest, true())
        .order_by(Sensor.sensor_id)
    )


async def sensor_states(
    session: AsyncSession, sensor_id: str | None = None
) -> list[SensorState]:
    stmt = _sensor_states_query()
    if sensor_id is not None:
        stmt = stmt.where(Sensor.sensor_id == sensor_id)
    rows = (await session.execute(stmt)).all()
    return [SensorState(sensor, room, latest) for sensor, room, latest in rows]


async def _open_alert(
    session: AsyncSession, state: SensorState, kind: AlertKind, now: datetime
) -> None:
    temperature = (
        state.latest.temperature
        if kind == AlertKind.OUT_OF_RANGE and state.latest is not None
        else None
    )
    # The partial unique index allows one open alert per sensor and kind, so
    # this is a no-op if it is already open (even if two requests race).
    stmt = (
        insert(Alert)
        .values(
            sensor_id=state.sensor.sensor_id,
            room_number=state.room.room_number,
            kind=kind,
            temperature=temperature,
            opened_at=now,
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


async def _resolve_alerts(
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
    latest_temp = state.latest.temperature if state.latest else None
    wanted = wanted_alerts(latest_temp, state.last_seen, now, rules)
    for kind in wanted:
        await _open_alert(session, state, kind, now)
    await _resolve_alerts(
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
    states = await sensor_states(session, sensor_id)
    if not states:
        logger.warning("reading from unregistered sensor %s: no alerts", sensor_id)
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
