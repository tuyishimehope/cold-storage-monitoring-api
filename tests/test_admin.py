"""Login, role checks and admin actions."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import PASSWORD, bearer, make_client_user

pytestmark = pytest.mark.anyio

ROOM: dict[str, Any] = {
    "room_number": 1,
    "name": "Vaccines A",
    "min_c": 2.0,
    "max_c": 8.0,
    "alert_delay_minutes": 0,
    "contacts": [
        {"name": "Ops", "address": "ops@example.com"},
        {"name": "Manager", "address": "+250788000111"},
    ],
}


async def _login(client: AsyncClient, email: str, password: str) -> Any:
    return await client.post(
        "/api/v1/auth/token", data={"username": email, "password": password}
    )


# --- Auth ------------------------------------------------------------------------


async def test_login_returns_a_token_that_works(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await _login(client, "Admin@Example.com", PASSWORD)  # any case
    assert response.status_code == 200
    token = response.json()["access_token"]

    listed = await client.get(
        "/api/v1/admin/sensors", headers={"Authorization": f"Bearer {token}"}
    )
    assert listed.status_code == 200


async def test_wrong_password_is_401(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await _login(client, "admin@example.com", "wrong-password")
    assert response.status_code == 401


async def test_admin_routes_need_a_token(client: AsyncClient) -> None:
    assert (await client.get("/api/v1/admin/sensors")).status_code == 401
    bad = {"Authorization": "Bearer not-a-token"}
    assert (await client.get("/api/v1/admin/sensors", headers=bad)).status_code == 401


async def test_client_users_cannot_use_admin_routes(
    client: AsyncClient, session: AsyncSession
) -> None:
    user = await make_client_user(session, "Pharma Ltd", "staff@pharma.example")
    response = await client.post("/api/v1/admin/rooms", json=ROOM, headers=bearer(user))
    assert response.status_code == 403


# --- Clients ---------------------------------------------------------------------


async def test_add_client_creates_a_login(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    body = {"name": "Pharma Ltd", "email": "staff@pharma.example", "password": PASSWORD}

    response = await client.post(
        "/api/v1/admin/clients", json=body, headers=admin_headers
    )

    assert response.status_code == 201
    assert response.json()["name"] == "Pharma Ltd"
    assert "password" not in response.json()
    assert (await _login(client, "staff@pharma.example", PASSWORD)).status_code == 200


async def test_client_email_must_be_unique(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    body = {"name": "A", "email": "admin@example.com", "password": PASSWORD}
    response = await client.post(
        "/api/v1/admin/clients", json=body, headers=admin_headers
    )
    assert response.status_code == 409


async def test_client_password_must_be_long_enough(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    body = {"name": "A", "email": "a@example.com", "password": "short"}
    response = await client.post(
        "/api/v1/admin/clients", json=body, headers=admin_headers
    )
    assert response.status_code == 422


# --- Rooms and sensors -----------------------------------------------------------


async def test_add_room_and_reject_duplicate(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    first = await client.post("/api/v1/admin/rooms", json=ROOM, headers=admin_headers)
    again = await client.post("/api/v1/admin/rooms", json=ROOM, headers=admin_headers)

    assert first.status_code == 201
    assert [c["address"] for c in first.json()["contacts"]] == [
        "ops@example.com",
        "+250788000111",
    ]
    assert again.status_code == 409


@pytest.mark.parametrize(
    "change",
    [
        {"min_c": 8.0, "max_c": 2.0},
        {"min_c": 5.0, "max_c": 5.0},
        {"contacts": [{"name": "Ops", "address": "ops@example.com"}]},  # one only
        {
            "contacts": [
                {"name": "A", "address": "ops@example.com"},
                {"name": "B", "address": "ops@example.com"},  # same address
            ]
        },
        {
            "contacts": [
                {"name": "A", "address": "not an address"},
                {"name": "B", "address": "b@example.com"},
            ]
        },
        {"room_number": 0},
    ],
)
async def test_invalid_room_is_422(
    client: AsyncClient, admin_headers: dict[str, str], change: dict[str, Any]
) -> None:
    response = await client.post(
        "/api/v1/admin/rooms", json=ROOM | change, headers=admin_headers
    )
    assert response.status_code == 422


async def test_add_sensors_and_list_them_with_their_type(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await client.post("/api/v1/admin/rooms", json=ROOM, headers=admin_headers)
    for sensor_id, kind in [("S-01-B", "humidity"), ("S-01-A", "temperature")]:
        response = await client.post(
            "/api/v1/admin/sensors",
            json={
                "sensor_id": sensor_id,
                "room_number": 1,
                "type_of_sensor": kind,
                "sensor_position": "back",
            },
            headers=admin_headers,
        )
        assert response.status_code == 201
        assert response.json()["api_key"].startswith("csk_")  # shown once

    listed = (await client.get("/api/v1/admin/sensors", headers=admin_headers)).json()

    assert [(s["sensor_id"], s["type_of_sensor"]) for s in listed] == [
        ("S-01-A", "temperature"),
        ("S-01-B", "humidity"),
    ]
    # The list never shows keys, only whether one is set.
    assert all(s["has_api_key"] and "api_key" not in s for s in listed)
    assert all(s["deactivated_at"] is None for s in listed)


async def test_new_sensor_key_works_for_that_sensor(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await client.post("/api/v1/admin/rooms", json=ROOM, headers=admin_headers)
    created = await client.post(
        "/api/v1/admin/sensors",
        json={
            "sensor_id": "S-01-A",
            "room_number": 1,
            "type_of_sensor": "temperature",
            "sensor_position": "door",
        },
        headers=admin_headers,
    )
    reading = {
        "sensor_id": "S-01-A",
        "type_of_sensor": "temperature",
        "room_number": 1,
        "sensor_position": "door",
        "sensor_time": "2026-12-01T08:00:00Z",
        "temperature": 5.0,
    }

    response = await client.post(
        "/api/v1/readings",
        json=reading,
        headers={"X-Sensor-Key": created.json()["api_key"]},
    )

    assert response.status_code == 201


async def test_sensor_needs_an_existing_room(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    sensor = {
        "sensor_id": "S-09-A",
        "room_number": 9,
        "type_of_sensor": "temperature",
        "sensor_position": "door",
    }
    response = await client.post(
        "/api/v1/admin/sensors", json=sensor, headers=admin_headers
    )
    assert response.status_code == 404


async def test_duplicate_sensor_is_409(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await client.post("/api/v1/admin/rooms", json=ROOM, headers=admin_headers)
    sensor = {
        "sensor_id": "S-01-A",
        "room_number": 1,
        "type_of_sensor": "temperature",
        "sensor_position": "door",
    }
    await client.post("/api/v1/admin/sensors", json=sensor, headers=admin_headers)
    again = await client.post(
        "/api/v1/admin/sensors", json=sensor, headers=admin_headers
    )
    assert again.status_code == 409


# --- Batches ---------------------------------------------------------------------


async def test_batch_is_added_then_ended_once(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    user = await make_client_user(session, "Pharma Ltd", "staff@pharma.example")
    await client.post("/api/v1/admin/rooms", json=ROOM, headers=admin_headers)
    batch = {
        "client_id": user.client_id,
        "room_number": 1,
        "label": "Lot 42",
        "start_at": "2026-12-01T08:00:00Z",
    }

    created = await client.post(
        "/api/v1/admin/batches", json=batch, headers=admin_headers
    )
    assert created.status_code == 201
    assert created.json()["end_at"] is None
    batch_id = created.json()["id"]

    too_early = await client.post(
        f"/api/v1/admin/batches/{batch_id}/end",
        json={"end_at": "2026-11-30T08:00:00Z"},
        headers=admin_headers,
    )
    assert too_early.status_code == 422

    ended = await client.post(
        f"/api/v1/admin/batches/{batch_id}/end",
        json={"end_at": "2026-12-03T08:00:00Z"},
        headers=admin_headers,
    )
    assert ended.status_code == 200
    assert ended.json()["end_at"] == "2026-12-03T08:00:00Z"

    again = await client.post(
        f"/api/v1/admin/batches/{batch_id}/end",
        json={"end_at": "2026-12-04T08:00:00Z"},
        headers=admin_headers,
    )
    assert again.status_code == 409


async def test_batch_needs_existing_client_and_room(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await client.post("/api/v1/admin/rooms", json=ROOM, headers=admin_headers)
    batch = {
        "client_id": 999,
        "room_number": 1,
        "label": "Lot 42",
        "start_at": "2026-12-01T08:00:00Z",
    }
    response = await client.post(
        "/api/v1/admin/batches", json=batch, headers=admin_headers
    )
    assert response.status_code == 404
