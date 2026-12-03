"""Current temperature of a room and its sensors (R2)."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models.model import Room, SensorReading
from app.schemas.rooms import ReadingStatus, RoomCurrent, SensorCurrent

# Order of urgency, used to pick the room's status from its sensors.
_URGENCY = list(ReadingStatus)


@dataclass(frozen=True)
class Rules:
    """Thresholds for one room: its own range, or the defaults if unregistered."""

    min_c: float
    max_c: float
    stale_after: timedelta

    @classmethod
    def from_settings(cls) -> "Rules":
        return cls(
            min_c=settings.TEMP_MIN_C,
            max_c=settings.TEMP_MAX_C,
            stale_after=timedelta(minutes=settings.STALE_AFTER_MINUTES),
        )

    @classmethod
    def for_room(cls, room: Room | None) -> "Rules":
        if room is None:
            return cls.from_settings()
        return cls(
            min_c=room.min_c,
            max_c=room.max_c,
            stale_after=timedelta(minutes=settings.STALE_AFTER_MINUTES),
        )


# --- Pure rules: no database, easy to test ----------------------------------


def is_stale(last_seen: datetime, now: datetime, rules: Rules) -> bool:
    # Uses received_at (server clock), because a sensor clock can be wrong.
    return now - last_seen > rules.stale_after


def is_out_of_range(temperature: float, rules: Rules) -> bool:
    # Exactly min_c and exactly max_c are safe.
    return temperature < rules.min_c or temperature > rules.max_c


def sensor_status(
    temperature: float, received_at: datetime, now: datetime, rules: Rules
) -> ReadingStatus:
    # Staleness first: an old value says nothing about the room right now.
    if is_stale(received_at, now, rules):
        return ReadingStatus.NO_RECENT_DATA
    if is_out_of_range(temperature, rules):
        return ReadingStatus.OUT_OF_RANGE
    return ReadingStatus.OK


def room_status(statuses: Sequence[ReadingStatus]) -> ReadingStatus:
    """A room is as bad as its worst sensor. Never average temperatures:
    3 °C at the back and 9 °C at the door average to a "safe" 6 °C."""
    return max(statuses, key=_URGENCY.index, default=ReadingStatus.OK)


# --- Database ----------------------------------------------------------------


async def latest_reading_per_sensor(
    session: AsyncSession, room_number: int
) -> list[SensorReading]:
    """Newest reading (by received_at) of each sensor that has reported in the room.

    DISTINCT ON keeps the first row per sensor_id in the ORDER BY order, and
    uses the (sensor_id, received_at) index. Good for v1; when a sensors table
    exists (R9), switch to a LATERAL ... LIMIT 1 join per registered sensor, so
    cost stays flat as history grows and never-seen sensors still appear.
    """
    stmt = (
        select(SensorReading)
        .where(SensorReading.room_number == room_number)
        .ext(distinct_on(SensorReading.sensor_id))
        .order_by(SensorReading.sensor_id, SensorReading.received_at.desc())
    )
    result = await session.scalars(stmt)
    return list(result.all())


async def get_current_room(
    session: AsyncSession,
    room_number: int,
    now: datetime,
    rules: Rules | None = None,
) -> RoomCurrent | None:
    """Current state of a room, or None if no sensor in it has ever reported."""
    rules = rules or Rules.for_room(await session.get(Room, room_number))
    readings = await latest_reading_per_sensor(session, room_number)
    if not readings:
        return None

    sensors = [
        SensorCurrent(
            sensor_id=r.sensor_id,
            sensor_position=r.sensor_position,
            temperature=r.temperature,
            sensor_time=r.sensor_time,
            received_at=r.received_at,
            status=sensor_status(r.temperature, r.received_at, now, rules),
        )
        for r in readings
    ]
    return RoomCurrent(
        room_number=room_number,
        status=room_status([s.status for s in sensors]),
        checked_at=now,
        sensors=sensors,
    )
