"""Each active sensor with its room, newest reading and open alerts.

Shared by the current room status and the alert checks, so both see sensors
the same way.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import Select, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.model import Alert, AlertKind, Room, RoomLimit, Sensor, SensorReading
from app.service.rules import Rules


@dataclass(frozen=True)
class SensorState:
    sensor: Sensor
    room: Room
    latest: SensorReading | None
    open_alerts: frozenset[AlertKind] = field(default_factory=frozenset)
    limits: dict[str, RoomLimit] = field(default_factory=dict)

    @property
    def rules(self) -> Rules:
        return Rules.for_sensor(self.room, self.sensor.type_of_sensor, self.limits)

    @property
    def last_seen(self) -> datetime:
        """When the sensor last reported, or when it became active if it hasn't
        since (so a new or reactivated sensor gets a grace period)."""
        if self.latest is None:
            return self.sensor.active_since
        # A reading from before the sensor became active doesn't count.
        return max(self.latest.received_at, self.sensor.active_since)

    @property
    def reading_since_active(self) -> SensorReading | None:
        """The newest reading, unless it predates the current active period
        (a value from before maintenance says nothing about now)."""
        if self.latest is None or self.latest.received_at < self.sensor.active_since:
            return None
        return self.latest


def _query() -> Select[Sensor, Room, SensorReading]:
    """LATERAL ... LIMIT 1 reads one index entry per sensor, so the cost stays
    flat as history grows, and sensors that never reported still appear."""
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
        .where(Sensor.deactivated_at.is_(None))
        .order_by(Sensor.sensor_id)
    )


async def sensor_states(
    session: AsyncSession,
    *,
    sensor_id: str | None = None,
    room_number: int | None = None,
) -> list[SensorState]:
    """Active sensors (optionally one sensor, or one room's sensors)."""
    stmt = _query()
    if sensor_id is not None:
        stmt = stmt.where(Sensor.sensor_id == sensor_id)
    if room_number is not None:
        stmt = stmt.where(Sensor.room_number == room_number)
    rows = (await session.execute(stmt)).all()
    if not rows:
        return []

    open_alerts: defaultdict[str, set[AlertKind]] = defaultdict(set)
    alert_rows = await session.execute(
        select(Alert.sensor_id, Alert.kind).where(
            Alert.resolved_at.is_(None),
            Alert.sensor_id.in_([sensor.sensor_id for sensor, _, _ in rows]),
        )
    )
    for alert_sensor_id, kind in alert_rows.all():
        open_alerts[alert_sensor_id].add(AlertKind(kind))

    limits = await room_limits(session, {room.room_number for _, room, _ in rows})
    return [
        SensorState(
            sensor,
            room,
            latest,
            frozenset(open_alerts[sensor.sensor_id]),
            limits.get(room.room_number, {}),
        )
        for sensor, room, latest in rows
    ]


async def room_limits(
    session: AsyncSession, room_numbers: set[int]
) -> dict[int, dict[str, RoomLimit]]:
    """Limits per room and sensor type (temperature's are on the room)."""
    result = await session.scalars(
        select(RoomLimit).where(RoomLimit.room_number.in_(room_numbers))
    )
    by_room: defaultdict[int, dict[str, RoomLimit]] = defaultdict(dict)
    for limit in result.all():
        by_room[limit.room_number][limit.type_of_sensor] = limit
    return dict(by_room)


async def rules_for(session: AsyncSession, sensor: Sensor, room: Room) -> Rules:
    limits = await room_limits(session, {room.room_number})
    return Rules.for_sensor(
        room, sensor.type_of_sensor, limits.get(room.room_number, {})
    )
