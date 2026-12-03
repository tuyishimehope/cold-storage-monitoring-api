"""Alerts end to end: ingest, checker, escalation, acknowledgement."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models import (
    Alert,
    AlertKind,
    AlertNotification,
    Room,
    Sensor,
    SensorReading,
)
from app.service.alerts.service import check_all
from tests.conftest import FakeNotifier, add_room, add_sensor

pytestmark = pytest.mark.anyio

PRIMARY = "ops@example.com"
BACKUP = "manager@example.com"


@dataclass
class Device:
    """A registered sensor as the API sees it: its row and its key."""

    sensor: Sensor
    key: str


@pytest.fixture
async def device(session: AsyncSession) -> Device:
    await add_room(session, 1)
    sensor, key = await add_sensor(session, "S-01-A")
    return Device(sensor, key)


@pytest.fixture
def sensor(device: Device) -> Sensor:
    return device.sensor


def _message(temperature: float, sensor_id: str = "S-01-A") -> dict[str, Any]:
    return {
        "sensor_id": sensor_id,
        "type_of_sensor": "temperature",
        "room_number": 1,
        "sensor_position": "near door",
        "sensor_time": datetime.now(UTC).isoformat(),
        "temperature": temperature,
    }


async def _post(client: AsyncClient, key: str | None, body: dict[str, Any]) -> Response:
    headers = {"X-Sensor-Key": key} if key is not None else {}
    return await client.post("/api/v1/readings", json=body, headers=headers)


@pytest.fixture
def send(client: AsyncClient, device: Device) -> Callable[[float], Awaitable[None]]:
    async def _send(temperature: float) -> None:
        response = await _post(client, device.key, _message(temperature))
        assert response.status_code == 201, response.text

    return _send


Send = Callable[[float], Awaitable[None]]


async def _alerts(session: AsyncSession) -> list[Alert]:
    result = await session.scalars(
        select(Alert).order_by(Alert.id).execution_options(populate_existing=True)
    )
    return list(result.all())


async def _readings_count(session: AsyncSession) -> int:
    return len((await session.scalars(select(SensorReading))).all())


def later(minutes: float) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=minutes)


# --- Sensor keys ------------------------------------------------------------------


async def test_reading_without_a_key_is_401(
    client: AsyncClient, session: AsyncSession, device: Device
) -> None:
    response = await _post(client, None, _message(5.0))
    assert response.status_code == 401
    assert await _readings_count(session) == 0


async def test_unknown_key_is_401_even_for_a_bad_message(
    client: AsyncClient, device: Device
) -> None:
    # An unknown caller learns nothing about the message format.
    response = await _post(client, "csk_wrong", {"nonsense": True})
    assert response.status_code == 401


async def test_key_of_another_sensor_is_403(
    client: AsyncClient, session: AsyncSession, device: Device
) -> None:
    _, other_key = await add_sensor(session, "S-01-B")
    response = await _post(client, other_key, _message(5.0))  # names S-01-A
    assert response.status_code == 403
    assert await _readings_count(session) == 0


async def test_rotated_key_replaces_the_old_one(
    client: AsyncClient, device: Device, admin_headers: dict[str, str]
) -> None:
    response = await client.post(
        "/api/v1/admin/sensors/S-01-A/rotate-key", headers=admin_headers
    )
    assert response.status_code == 200
    new_key = response.json()["api_key"]

    assert (await _post(client, device.key, _message(5.0))).status_code == 401
    assert (await _post(client, new_key, _message(5.0))).status_code == 201


# --- Out of range --------------------------------------------------------------


async def test_out_of_range_reading_alerts_the_primary_contact(
    session: AsyncSession, send: Send, notifier: FakeNotifier
) -> None:
    await send(9.5)

    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.OUT_OF_RANGE
    assert alert.temperature == 9.5
    assert alert.first_notified_at is not None
    assert notifier.contacts == [PRIMARY]
    assert "9.5 °C" in notifier.sent[0][1]


async def test_staying_out_of_range_is_one_alert_one_message(
    session: AsyncSession, send: Send, notifier: FakeNotifier
) -> None:
    for temperature in (9.0, 9.5, 10.0):
        await send(temperature)

    assert len(await _alerts(session)) == 1
    assert notifier.contacts == [PRIMARY]


async def test_hovering_at_the_edge_is_one_alert(
    session: AsyncSession, send: Send, notifier: FakeNotifier
) -> None:
    # 7.9 is in range, but not clearly enough to close the alert.
    for temperature in (8.1, 7.9, 8.1, 7.8, 8.2):
        await send(temperature)

    [alert] = await _alerts(session)
    assert alert.resolved_at is None
    assert notifier.contacts == [PRIMARY]


async def test_clearly_back_in_range_resolves_the_alert(
    session: AsyncSession, send: Send
) -> None:
    await send(9.0)
    await send(7.5)  # max 8.0 minus the 0.5 margin

    [alert] = await _alerts(session)
    assert alert.resolved_at is not None


async def test_in_range_reading_raises_nothing(
    session: AsyncSession, send: Send, notifier: FakeNotifier
) -> None:
    await send(5.0)
    assert await _alerts(session) == []
    assert notifier.sent == []


async def test_room_range_is_per_room(session: AsyncSession, send: Send) -> None:
    room = await session.get(Room, 1)
    assert room is not None
    room.min_c, room.max_c = -25.0, -18.0  # a freezer
    await session.commit()

    await send(-20.0)
    assert await _alerts(session) == []
    await send(5.0)
    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.OUT_OF_RANGE


# --- Silence (the checker) -------------------------------------------------------


async def test_checker_alerts_when_a_sensor_goes_silent(
    session: AsyncSession, send: Send, notifier: FakeNotifier
) -> None:
    await send(5.0)

    await check_all(session, notifier, later(5))
    assert await _alerts(session) == []

    await check_all(session, notifier, later(11))
    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.SENSOR_SILENT
    assert notifier.contacts == [PRIMARY]
    assert "no reading" in notifier.sent[0][1]


async def test_registered_sensor_that_never_reported_goes_silent(
    session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    await check_all(session, notifier, sensor.active_since + timedelta(minutes=11))
    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.SENSOR_SILENT


async def test_a_new_reading_resolves_silence(
    session: AsyncSession, sensor: Sensor, send: Send, notifier: FakeNotifier
) -> None:
    await check_all(session, notifier, sensor.active_since + timedelta(minutes=11))
    await send(5.0)

    [alert] = await _alerts(session)
    assert alert.resolved_at is not None


# --- Deactivated sensors ---------------------------------------------------------


async def test_deactivating_resolves_alerts_and_stops_watching(
    client: AsyncClient,
    session: AsyncSession,
    send: Send,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
) -> None:
    await send(9.5)

    response = await client.post(
        "/api/v1/admin/sensors/S-01-A/deactivate", headers=admin_headers
    )
    assert response.status_code == 200
    assert response.json()["deactivated_at"] is not None

    [alert] = await _alerts(session)
    assert alert.resolved_at is not None
    # Whoever was told hears that it's over; then, long after, a removed
    # sensor is not "silent", and nobody is told anything more.
    await check_all(session, notifier, later(24 * 60))
    assert len(await _alerts(session)) == 1
    assert notifier.contacts == [PRIMARY, PRIMARY]
    assert notifier.sent[1][1].startswith("RESOLVED")


async def test_deactivated_sensor_cannot_send(
    client: AsyncClient, device: Device, admin_headers: dict[str, str]
) -> None:
    await client.post("/api/v1/admin/sensors/S-01-A/deactivate", headers=admin_headers)
    response = await _post(client, device.key, _message(5.0))
    assert response.status_code == 401


async def test_reactivated_sensor_gets_a_fresh_grace_period(
    client: AsyncClient,
    session: AsyncSession,
    device: Device,
    send: Send,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
) -> None:
    await send(9.5)  # bad value just before maintenance
    path = "/api/v1/admin/sensors/S-01-A"
    await client.post(f"{path}/deactivate", headers=admin_headers)
    response = await client.post(f"{path}/reactivate", headers=admin_headers)
    assert response.status_code == 200
    reactivated_at = datetime.fromisoformat(response.json()["active_since"])

    # Neither the old bad value nor the long gap count against it.
    await check_all(session, notifier, reactivated_at + timedelta(minutes=5))
    assert [a.resolved_at is not None for a in await _alerts(session)] == [True]

    # But it must report within the usual time.
    await check_all(session, notifier, reactivated_at + timedelta(minutes=11))
    assert [a.kind for a in await _alerts(session) if a.resolved_at is None] == [
        AlertKind.SENSOR_SILENT
    ]


async def test_deactivate_twice_is_409(
    client: AsyncClient, device: Device, admin_headers: dict[str, str]
) -> None:
    path = "/api/v1/admin/sensors/S-01-A"
    await client.post(f"{path}/deactivate", headers=admin_headers)
    again = await client.post(f"{path}/deactivate", headers=admin_headers)
    assert again.status_code == 409
    unknown = await client.post(
        "/api/v1/admin/sensors/NOPE/deactivate", headers=admin_headers
    )
    assert unknown.status_code == 404


# --- Escalation ------------------------------------------------------------------


@pytest.fixture
def no_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests jump the clock ahead; keep the sensor from also going silent."""
    monkeypatch.setattr(settings, "STALE_AFTER_MINUTES", 24 * 60)


async def test_unacknowledged_alert_escalates_to_backup_once(
    session: AsyncSession, send: Send, notifier: FakeNotifier, no_silence: None
) -> None:
    await send(9.5)

    await check_all(session, notifier, later(10))
    assert notifier.contacts == [PRIMARY]  # not yet

    await check_all(session, notifier, later(16))
    await check_all(session, notifier, later(30))
    assert notifier.contacts == [PRIMARY, BACKUP]
    assert notifier.sent[1][1].startswith("ESCALATED")
    assert "Acknowledge: http" in notifier.sent[1][1]

    proof = (await session.scalars(select(AlertNotification))).all()
    assert [(n.purpose, n.contact) for n in proof] == [
        ("alert", PRIMARY),
        ("escalation", BACKUP),
    ]


async def test_acknowledged_alert_is_not_escalated(
    client: AsyncClient,
    session: AsyncSession,
    send: Send,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
    no_silence: None,
) -> None:
    await send(9.5)
    [alert] = await _alerts(session)

    response = await client.post(
        f"/api/v1/alerts/{alert.id}/acknowledge", headers=admin_headers
    )
    assert response.status_code == 200
    assert response.json()["acknowledged_at"] is not None

    await check_all(session, notifier, later(60))
    assert notifier.contacts == [PRIMARY]


async def test_failed_message_is_retried_by_the_checker(
    session: AsyncSession, send: Send, notifier: FakeNotifier
) -> None:
    notifier.fail = True
    await send(9.5)  # the reading is still accepted
    [alert] = await _alerts(session)
    assert alert.first_notified_at is None

    notifier.fail = False
    await check_all(session, notifier, later(1))
    assert notifier.contacts == [PRIMARY]


# --- Admin views -----------------------------------------------------------------


async def test_admin_lists_open_alerts_and_their_notifications(
    client: AsyncClient, send: Send, admin_headers: dict[str, str]
) -> None:
    await send(9.5)

    alerts = (await client.get("/api/v1/alerts", headers=admin_headers)).json()
    assert [a["kind"] for a in alerts] == ["out_of_range"]

    sent = (
        await client.get(
            f"/api/v1/alerts/{alerts[0]['id']}/notifications", headers=admin_headers
        )
    ).json()
    assert [(n["purpose"], n["contact"]) for n in sent] == [("alert", PRIMARY)]


async def test_acknowledge_unknown_alert_is_404(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.post(
        "/api/v1/alerts/999/acknowledge", headers=admin_headers
    )
    assert response.status_code == 404
