"""Current temperature of a room and its sensors (R2)."""

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Alert, Room, SensorReading
from app.schemas.rooms import ReadingStatus, RoomCurrent, RoomOverview, SensorCurrent
from app.service.rules import Rules, is_out_of_range, is_stale, unit_for
from app.service.sensors.state import SensorState, sensor_states

# Order of urgency, used to pick the room's status from its sensors.
_URGENCY = list(ReadingStatus)


# --- Pure rules: no database, easy to test ----------------------------------


def sensor_status(
    latest: SensorReading | None, now: datetime, rules: Rules
) -> ReadingStatus:
    # A sensor that never reported tells us nothing about the room.
    if latest is None:
        return ReadingStatus.NO_RECENT_DATA
    # Staleness first: an old value says nothing about the room right now.
    if is_stale(latest.received_at, now, rules):
        return ReadingStatus.NO_RECENT_DATA
    if is_out_of_range(latest.temperature, rules):
        return ReadingStatus.OUT_OF_RANGE
    return ReadingStatus.OK


def room_status(statuses: Sequence[ReadingStatus]) -> ReadingStatus:
    """A room is as bad as its worst sensor. Never average temperatures:
    3 °C at the back and 9 °C at the door average to a "safe" 6 °C.
    A room without active sensors has no data, which is not "ok"."""
    return max(statuses, key=_URGENCY.index, default=ReadingStatus.NO_RECENT_DATA)


def _sensor_current(state: SensorState, now: datetime) -> SensorCurrent:
    latest = state.latest
    return SensorCurrent(
        sensor_id=state.sensor.sensor_id,
        type_of_sensor=state.sensor.type_of_sensor,
        unit=unit_for(state.sensor.type_of_sensor),
        sensor_position=state.sensor.sensor_position,
        temperature=latest.temperature if latest else None,
        sensor_time=latest.sensor_time if latest else None,
        received_at=latest.received_at if latest else None,
        status=sensor_status(latest, now, state.rules),
    )


# --- Database ----------------------------------------------------------------


def _room_current(
    room_number: int, states: list[SensorState], now: datetime
) -> RoomCurrent:
    sensors = [_sensor_current(state, now) for state in states]
    return RoomCurrent(
        room_number=room_number,
        status=room_status([s.status for s in sensors]),
        checked_at=now,
        sensors=sensors,
    )


async def get_current_room(
    session: AsyncSession, room_number: int, now: datetime
) -> RoomCurrent | None:
    """Current state of a registered room and each of its active sensors
    (each against its own type's limits), including sensors that never
    reported. None if the room is unknown."""
    if await session.get(Room, room_number) is None:
        return None
    states = await sensor_states(session, room_number=room_number)
    return _room_current(room_number, states, now)


async def rooms_overview(session: AsyncSession, now: datetime) -> list[RoomOverview]:
    """Every room at a glance, for a wall dashboard (a fixed number of
    queries, however many rooms)."""
    rooms = (await session.scalars(select(Room).order_by(Room.room_number))).all()
    by_room: defaultdict[int, list[SensorState]] = defaultdict(list)
    for state in await sensor_states(session):
        by_room[state.room.room_number].append(state)
    open_alerts: defaultdict[int, dict[str, int]] = defaultdict(dict)
    for room_number, kind, count in (
        await session.execute(
            select(Alert.room_number, Alert.kind, func.count())
            .where(Alert.resolved_at.is_(None))
            .group_by(Alert.room_number, Alert.kind)
        )
    ).all():
        open_alerts[room_number][kind] = count
    return [
        RoomOverview(
            name=room.name,
            open_alerts=open_alerts[room.room_number],
            **_room_current(
                room.room_number, by_room[room.room_number], now
            ).model_dump(),
        )
        for room in rooms
    ]
