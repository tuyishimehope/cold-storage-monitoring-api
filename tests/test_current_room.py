"""GET /api/v1/rooms/{room_number}/current against a real (test) Postgres."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import SensorReading

pytestmark = pytest.mark.anyio


def _reading(
    sensor_id: str,
    temperature: float,
    minutes_ago: float,
    room_number: int = 1,
    position: str = "near door",
    sensor_time: datetime | None = None,
) -> SensorReading:
    received_at = datetime.now(UTC) - timedelta(minutes=minutes_ago)
    return SensorReading(
        sensor_id=sensor_id,
        type_of_sensor="temperature",
        room_number=room_number,
        sensor_position=position,
        sensor_time=sensor_time or received_at,
        temperature=temperature,
        received_at=received_at,
    )


async def _add(session: AsyncSession, *readings: SensorReading) -> None:
    session.add_all(readings)
    await session.commit()


async def test_two_sensors_each_show_their_newest_reading(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _add(
        session,
        _reading("S-01-A", 4.0, minutes_ago=3),
        _reading("S-01-A", 9.5, minutes_ago=1),  # newest for A
        _reading("S-01-B", 3.0, minutes_ago=2, position="back"),  # only one for B
        _reading("S-02-A", 5.0, minutes_ago=1, room_number=2),  # other room
    )

    response = await client.get("/api/v1/rooms/1/current")

    assert response.status_code == 200
    body = response.json()
    sensors = {s["sensor_id"]: s for s in body["sensors"]}
    assert set(sensors) == {"S-01-A", "S-01-B"}
    assert sensors["S-01-A"]["temperature"] == 9.5
    assert sensors["S-01-A"]["status"] == "out_of_range"
    assert sensors["S-01-B"]["status"] == "ok"
    assert body["status"] == "out_of_range"  # the room shows its worst sensor


async def test_silent_sensor_shows_no_recent_data(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _add(
        session,
        _reading("S-01-A", 5.0, minutes_ago=1),
        _reading("S-01-B", 5.0, minutes_ago=25, position="back"),  # went silent
    )

    body = (await client.get("/api/v1/rooms/1/current")).json()

    sensors = {s["sensor_id"]: s for s in body["sensors"]}
    assert sensors["S-01-A"]["status"] == "ok"
    assert sensors["S-01-B"]["status"] == "no_recent_data"
    assert body["status"] == "no_recent_data"


async def test_newest_is_by_server_clock_not_sensor_clock(
    client: AsyncClient, session: AsyncSession
) -> None:
    # The sensor clock is a year ahead on the older message. The server clock
    # (received_at) decides which reading is newest.
    wrong_clock = datetime.now(UTC) + timedelta(days=365)
    await _add(
        session,
        _reading("S-01-A", 3.0, minutes_ago=5, sensor_time=wrong_clock),
        _reading("S-01-A", 6.0, minutes_ago=1),
    )

    body = (await client.get("/api/v1/rooms/1/current")).json()

    assert [s["temperature"] for s in body["sensors"]] == [6.0]


async def test_room_without_readings_is_404(client: AsyncClient) -> None:
    response = await client.get("/api/v1/rooms/7/current")
    assert response.status_code == 404


async def test_room_number_must_be_positive(client: AsyncClient) -> None:
    response = await client.get("/api/v1/rooms/0/current")
    assert response.status_code == 422
