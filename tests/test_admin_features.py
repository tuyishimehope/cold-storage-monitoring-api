"""Contact lists, limits per sensor type, calibration, sensor health and
several logins per client."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Alert, AlertKind, UserAccount
from app.service.alerts.service import check_all
from tests.conftest import (
    BACKUP,
    PASSWORD,
    PRIMARY,
    FakeNotifier,
    add_room,
    add_sensor,
    later,
    post_reading,
)

pytestmark = pytest.mark.anyio


async def _alerts(session: AsyncSession) -> list[Alert]:
    result = await session.scalars(
        select(Alert).order_by(Alert.id).execution_options(populate_existing=True)
    )
    return list(result.all())


# --- Contacts -------------------------------------------------------------------------


async def test_replaced_contacts_get_the_next_alerts(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "S-1")
    contacts = [
        {"name": "Night shift", "address": "+250788000111"},
        {"name": "Ops", "address": "https://hooks.example.com/cold"},
        {"name": "Manager", "address": BACKUP},
    ]

    response = await client.put(
        "/api/v1/admin/rooms/1/contacts", json=contacts, headers=admin_headers
    )

    assert response.status_code == 200, response.text
    room = response.json()
    assert [(c["position"], c["address"]) for c in room["contacts"]] == [
        (1, "+250788000111"),
        (2, "https://hooks.example.com/cold"),
        (3, BACKUP),
    ]
    await post_reading(client, key, "S-1", 12.0)
    assert notifier.contacts == ["+250788000111"]


async def test_contact_on_duty_is_told_first(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
    no_silence: None,
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "S-1")
    now = datetime.now(UTC)
    # The first contact's shift ended an hour ago (SITE_TIMEZONE is UTC).
    off = {
        "name": "Day shift",
        "address": PRIMARY,
        "on_duty_from": (now - timedelta(hours=9)).time().isoformat("minutes"),
        "on_duty_to": (now - timedelta(hours=1)).time().isoformat("minutes"),
    }
    on = {"name": "Manager", "address": BACKUP}
    response = await client.put(
        "/api/v1/admin/rooms/1/contacts", json=[off, on], headers=admin_headers
    )
    assert response.status_code == 200, response.text

    await post_reading(client, key, "S-1", 12.0)
    assert notifier.contacts == [BACKUP]
    # Nobody reacts: the one off duty is still the next to try.
    await check_all(session, notifier, later(16))
    assert notifier.contacts == [BACKUP, PRIMARY]


@pytest.mark.parametrize(
    "contacts",
    [
        [{"name": "A", "address": PRIMARY}],
        [{"name": "A", "address": PRIMARY}, {"name": "B", "address": "nope"}],
        [
            {"name": "A", "address": PRIMARY, "on_duty_from": "08:00"},
            {"name": "B", "address": BACKUP},
        ],
        [
            {"name": "A", "address": PRIMARY, "days": [0, 0]},
            {"name": "B", "address": BACKUP},
        ],
        [
            {"name": "A", "address": PRIMARY, "days": [7]},
            {"name": "B", "address": BACKUP},
        ],
    ],
)
async def test_invalid_contacts_are_422(
    client: AsyncClient,
    session: AsyncSession,
    admin_headers: dict[str, str],
    contacts: list[dict[str, Any]],
) -> None:
    await add_room(session, 1)
    response = await client.put(
        "/api/v1/admin/rooms/1/contacts", json=contacts, headers=admin_headers
    )
    assert response.status_code == 422


async def test_room_update(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await add_room(session, 1)
    response = await client.patch(
        "/api/v1/admin/rooms/1",
        json={"name": "Vaccines", "alert_delay_minutes": 15},
        headers=admin_headers,
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Vaccines"
    assert response.json()["alert_delay_minutes"] == 15


# --- Limits per sensor type -----------------------------------------------------------


async def test_door_left_open_raises_an_alert(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "D-1", type_of_sensor="door")
    response = await client.put(
        "/api/v1/admin/rooms/1/limits/door",
        json={"max_value": 0},
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["limits"] == [
        {"type_of_sensor": "temperature", "min_value": 2.0, "max_value": 8.0},
        {"type_of_sensor": "door", "min_value": None, "max_value": 0.0},
    ]

    await post_reading(client, key, "D-1", 0, type_of_sensor="door")
    assert await _alerts(session) == []

    await post_reading(client, key, "D-1", 1, type_of_sensor="door")
    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.OUT_OF_RANGE
    message = notifier.sent[0][1]
    assert "outside the safe range (at most 0.0)" in message
    assert "°C" not in message


async def test_humidity_without_limits_only_checks_silence(
    client: AsyncClient, session: AsyncSession
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "H-1", type_of_sensor="humidity")

    await post_reading(client, key, "H-1", 99.0, type_of_sensor="humidity")

    assert await _alerts(session) == []


async def test_humidity_limits(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "H-1", type_of_sensor="humidity")
    await client.put(
        "/api/v1/admin/rooms/1/limits/humidity",
        json={"min_value": 30, "max_value": 70},
        headers=admin_headers,
    )

    await post_reading(client, key, "H-1", 85.0, type_of_sensor="humidity")
    assert len(await _alerts(session)) == 1

    # Removing the limit: nothing more to check, so the alert resolves on the
    # next reading.
    response = await client.delete(
        "/api/v1/admin/rooms/1/limits/humidity", headers=admin_headers
    )
    assert [lim["type_of_sensor"] for lim in response.json()["limits"]] == [
        "temperature"
    ]
    await post_reading(client, key, "H-1", 85.0, type_of_sensor="humidity")
    [alert] = await _alerts(session)
    assert alert.resolved_at is not None


async def test_temperature_limit_updates_the_room(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await add_room(session, 1)
    response = await client.put(
        "/api/v1/admin/rooms/1/limits/temperature",
        json={"min_value": -25, "max_value": -15},
        headers=admin_headers,
    )
    assert (response.json()["min_c"], response.json()["max_c"]) == (-25, -15)
    one_sided = await client.put(
        "/api/v1/admin/rooms/1/limits/temperature",
        json={"max_value": -15},
        headers=admin_headers,
    )
    assert one_sided.status_code == 422


# --- Calibration ----------------------------------------------------------------------


async def test_calibration_offset_applies_to_new_readings(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "S-1")
    before = await post_reading(client, key, "S-1", 5.0)

    now = datetime.now(UTC)
    response = await client.post(
        "/api/v1/admin/sensors/S-1/calibration",
        json={
            "offset_c": -0.4,
            "calibrated_at": now.isoformat(),
            "due_at": (now + timedelta(days=365)).isoformat(),
        },
        headers=admin_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["calibration_offset_c"] == -0.4

    after = await post_reading(client, key, "S-1", 5.0)

    assert (before["temperature"], before["raw_temperature"]) == (5.0, 5.0)
    assert (after["temperature"], after["raw_temperature"]) == (4.6, 5.0)
    assert after["calibration_offset_c"] == -0.4


async def test_calibrated_value_decides_alerts(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "S-1")
    now = datetime.now(UTC)
    await client.post(
        "/api/v1/admin/sensors/S-1/calibration",
        json={"offset_c": -1.0, "calibrated_at": now.isoformat()},
        headers=admin_headers,
    )

    await post_reading(client, key, "S-1", 8.5)  # really 7.5: fine

    assert await _alerts(session) == []


# --- Sensor health --------------------------------------------------------------------


async def test_sensor_health_flags(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await add_room(session, 1)
    _, low = await add_sensor(session, "S-1")
    _, ok = await add_sensor(session, "S-2")
    await add_sensor(session, "S-3")  # never reported
    await post_reading(client, low, "S-1", 5.0, battery_pct=12, signal_dbm=-90)
    await post_reading(client, ok, "S-2", 5.0, battery_pct=80)
    past = datetime.now(UTC) - timedelta(days=400)
    await client.post(
        "/api/v1/admin/sensors/S-2/calibration",
        json={
            "offset_c": 0.1,
            "calibrated_at": past.isoformat(),
            "due_at": (past + timedelta(days=365)).isoformat(),
        },
        headers=admin_headers,
    )

    response = await client.get("/api/v1/admin/sensors/health", headers=admin_headers)

    assert response.status_code == 200
    health = {h["sensor_id"]: h for h in response.json()}
    assert health["S-1"]["battery_low"] is True
    assert health["S-1"]["signal_dbm"] == -90
    assert health["S-1"]["calibration_overdue"] is False
    assert health["S-2"]["battery_low"] is False
    assert health["S-2"]["calibration_overdue"] is True
    assert health["S-3"]["last_seen"] is None
    assert health["S-3"]["battery_low"] is False
    assert not any(h["silent"] for h in health.values())  # all just started


async def test_invalid_reading_health_data_is_422(
    client: AsyncClient, session: AsyncSession
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "S-1")
    response = await client.post(
        "/api/v1/readings",
        json={
            "sensor_id": "S-1",
            "type_of_sensor": "temperature",
            "room_number": 1,
            "sensor_position": "door",
            "sensor_time": datetime.now(UTC).isoformat(),
            "temperature": 5.0,
            "battery_pct": 140,
        },
        headers={"X-Sensor-Key": key},
    )
    assert response.status_code == 422


# --- Several logins per client --------------------------------------------------------


async def _new_client(client: AsyncClient, admin_headers: dict[str, str]) -> int:
    response = await client.post(
        "/api/v1/admin/clients",
        json={"name": "Pharma", "email": "lead@pharma.example", "password": PASSWORD},
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    client_id: int = response.json()["id"]
    return client_id


async def _login(client: AsyncClient, email: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/token", data={"username": email, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_manager_adds_and_switches_off_colleagues(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await _new_client(client, admin_headers)
    lead = await _login(client, "lead@pharma.example")

    response = await client.post(
        "/api/v1/me/users",
        json={"email": "Staff@Pharma.example", "password": PASSWORD},
        headers=lead,
    )
    assert response.status_code == 201, response.text
    staff_user = response.json()
    assert staff_user["email"] == "staff@pharma.example"
    assert staff_user["can_manage_users"] is False

    staff = await _login(client, "staff@pharma.example")
    assert (await client.get("/api/v1/me/batches", headers=staff)).status_code == 200
    # Staff can't manage logins.
    assert (await client.get("/api/v1/me/users", headers=staff)).status_code == 403

    users = (await client.get("/api/v1/me/users", headers=lead)).json()
    assert {u["email"] for u in users} == {
        "lead@pharma.example",
        "staff@pharma.example",
    }

    response = await client.post(
        f"/api/v1/me/users/{staff_user['id']}/deactivate", headers=lead
    )
    assert response.status_code == 200
    assert response.json()["is_active"] is False
    # The token already issued stops working, and so does logging in.
    assert (await client.get("/api/v1/me/batches", headers=staff)).status_code == 401
    refused = await client.post(
        "/api/v1/auth/token",
        data={"username": "staff@pharma.example", "password": PASSWORD},
    )
    assert refused.status_code == 401

    await client.post(f"/api/v1/me/users/{staff_user['id']}/reactivate", headers=lead)
    assert (await client.get("/api/v1/me/batches", headers=staff)).status_code == 200


async def test_manager_cannot_touch_another_clients_logins(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await _new_client(client, admin_headers)
    lead = await _login(client, "lead@pharma.example")
    response = await client.post(
        "/api/v1/admin/clients",
        json={"name": "Foods", "email": "lead@foods.example", "password": PASSWORD},
        headers=admin_headers,
    )
    foods_lead = await session.scalar(
        select(UserAccount).where(UserAccount.email == "lead@foods.example")
    )
    assert response.status_code == 201 and foods_lead is not None

    response = await client.post(
        f"/api/v1/me/users/{foods_lead.id}/deactivate", headers=lead
    )
    assert response.status_code == 404


async def test_manager_cannot_switch_themselves_off(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await _new_client(client, admin_headers)
    lead_headers = await _login(client, "lead@pharma.example")
    lead = await session.scalar(
        select(UserAccount).where(UserAccount.email == "lead@pharma.example")
    )
    assert lead is not None

    response = await client.post(
        f"/api/v1/me/users/{lead.id}/deactivate", headers=lead_headers
    )

    assert response.status_code == 422


async def test_duplicate_login_email_is_409(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    await _new_client(client, admin_headers)
    lead = await _login(client, "lead@pharma.example")
    response = await client.post(
        "/api/v1/me/users",
        json={"email": "lead@pharma.example", "password": PASSWORD},
        headers=lead,
    )
    assert response.status_code == 409


async def test_admin_can_switch_off_a_client_login(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await _new_client(client, admin_headers)
    lead_headers = await _login(client, "lead@pharma.example")
    lead = await session.scalar(
        select(UserAccount).where(UserAccount.email == "lead@pharma.example")
    )
    assert lead is not None

    response = await client.post(
        f"/api/v1/admin/users/{lead.id}/deactivate", headers=admin_headers
    )

    assert response.status_code == 200
    assert (
        await client.get("/api/v1/me/batches", headers=lead_headers)
    ).status_code == 401
