"""History for a chosen period: whole room (admin) and own batches (client)."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Batch, Room, SensorReading, UserAccount
from tests.conftest import bearer, make_client_user

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 12, 1, 0, 0, tzinfo=UTC)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def iso(moment: datetime) -> str:
    return moment.isoformat()


def _reading(hours: float, room_number: int = 1, temp: float = 5.0) -> SensorReading:
    return SensorReading(
        sensor_id=f"S-{room_number}",
        type_of_sensor="temperature",
        room_number=room_number,
        sensor_position="door",
        sensor_time=at(hours),
        temperature=temp,
        received_at=at(hours),
    )


@pytest.fixture
async def readings(session: AsyncSession) -> None:
    """One reading per hour for 10 hours in room 1, plus room 2 noise."""
    session.add_all(
        [_reading(h, temp=float(h)) for h in range(10)]
        + [_reading(h, room_number=2) for h in range(10)]
    )
    await session.commit()


async def _add_room(session: AsyncSession, number: int) -> None:
    session.add(
        Room(
            room_number=number,
            name=f"Room {number}",
            min_c=2.0,
            max_c=8.0,
            primary_contact="ops@example.com",
            backup_contact="boss@example.com",
        )
    )
    await session.commit()


async def _add_batch(
    session: AsyncSession,
    user: UserAccount,
    start: datetime,
    end: datetime | None,
    room_number: int = 1,
) -> int:
    assert user.client_id is not None
    batch = Batch(
        client_id=user.client_id,
        room_number=room_number,
        label="Lot",
        start_at=start,
        end_at=end,
    )
    session.add(batch)
    await session.commit()
    return batch.id


# --- Admin: room history ---------------------------------------------------------


async def test_room_history_for_a_period(
    client: AsyncClient, readings: None, admin_headers: dict[str, str]
) -> None:
    response = await client.get(
        "/api/v1/rooms/1/readings",
        params={"start": iso(at(2)), "end": iso(at(5))},
        headers=admin_headers,
    )

    assert response.status_code == 200
    body = response.json()
    # start is inclusive, end exclusive; room 2 is not included.
    assert [r["temperature"] for r in body["readings"]] == [2.0, 3.0, 4.0]
    assert {r["room_number"] for r in body["readings"]} == {1}
    assert body["next_after_id"] is None


async def test_room_history_pages(
    client: AsyncClient, readings: None, admin_headers: dict[str, str]
) -> None:
    seen: list[float] = []
    params: dict[str, str | int] = {"limit": 4}
    while True:
        body = (
            await client.get(
                "/api/v1/rooms/1/readings", params=params, headers=admin_headers
            )
        ).json()
        seen += [r["temperature"] for r in body["readings"]]
        if body["next_after_id"] is None:
            break
        params["after_id"] = body["next_after_id"]

    assert seen == [float(h) for h in range(10)]


async def test_end_before_start_is_422(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.get(
        "/api/v1/rooms/1/readings",
        params={"start": iso(at(5)), "end": iso(at(2))},
        headers=admin_headers,
    )
    assert response.status_code == 422


async def test_period_needs_a_timezone(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.get(
        "/api/v1/rooms/1/readings",
        params={"start": "2026-12-01T00:00:00"},
        headers=admin_headers,
    )
    assert response.status_code == 422


async def test_clients_cannot_read_whole_room_history(
    client: AsyncClient, session: AsyncSession
) -> None:
    user = await make_client_user(session, "Pharma", "staff@pharma.example")
    response = await client.get("/api/v1/rooms/1/readings", headers=bearer(user))
    assert response.status_code == 403


# --- Client: own batches only ------------------------------------------------------


async def test_client_sees_only_their_batch_span(
    client: AsyncClient, session: AsyncSession, readings: None
) -> None:
    await _add_room(session, 1)
    user = await make_client_user(session, "Pharma", "staff@pharma.example")
    batch_id = await _add_batch(session, user, start=at(3), end=at(6))

    # Asking for everything still gives only hours 3, 4, 5.
    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/readings",
        params={"start": iso(at(-100)), "end": iso(at(100))},
        headers=bearer(user),
    )

    assert response.status_code == 200
    assert [r["temperature"] for r in response.json()["readings"]] == [3.0, 4.0, 5.0]


async def test_client_period_inside_batch(
    client: AsyncClient, session: AsyncSession, readings: None
) -> None:
    await _add_room(session, 1)
    user = await make_client_user(session, "Pharma", "staff@pharma.example")
    batch_id = await _add_batch(session, user, start=at(1), end=None)  # still in

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/readings",
        params={"start": iso(at(7))},
        headers=bearer(user),
    )

    assert [r["temperature"] for r in response.json()["readings"]] == [7.0, 8.0, 9.0]


async def test_client_period_outside_batch_is_empty(
    client: AsyncClient, session: AsyncSession, readings: None
) -> None:
    await _add_room(session, 1)
    user = await make_client_user(session, "Pharma", "staff@pharma.example")
    batch_id = await _add_batch(session, user, start=at(3), end=at(6))

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/readings",
        params={"start": iso(at(7)), "end": iso(at(9))},
        headers=bearer(user),
    )

    assert response.status_code == 200
    assert response.json()["readings"] == []


async def test_another_clients_batch_is_404(
    client: AsyncClient, session: AsyncSession, readings: None
) -> None:
    await _add_room(session, 1)
    owner = await make_client_user(session, "Pharma", "staff@pharma.example")
    other = await make_client_user(session, "Foods", "staff@foods.example")
    batch_id = await _add_batch(session, owner, start=at(0), end=None)

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/readings", headers=bearer(other)
    )

    assert response.status_code == 404


async def test_client_lists_only_their_batches(
    client: AsyncClient, session: AsyncSession
) -> None:
    await _add_room(session, 1)
    owner = await make_client_user(session, "Pharma", "staff@pharma.example")
    other = await make_client_user(session, "Foods", "staff@foods.example")
    mine = await _add_batch(session, owner, start=at(0), end=None)
    await _add_batch(session, other, start=at(0), end=None)

    response = await client.get("/api/v1/me/batches", headers=bearer(owner))

    assert [b["id"] for b in response.json()] == [mine]


async def test_admins_have_no_client_routes(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.get("/api/v1/me/batches", headers=admin_headers)
    assert response.status_code == 403
