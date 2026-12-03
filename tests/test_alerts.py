"""Alerts end to end: ingest, checker, escalation, acknowledgement."""

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models import Alert, AlertKind, AlertNotification, Room, Sensor
from app.service.alerts.service import check_all
from tests.conftest import FakeNotifier

pytestmark = pytest.mark.anyio

PRIMARY = "ops@example.com"
BACKUP = "manager@example.com"


@pytest.fixture
async def sensor(session: AsyncSession) -> Sensor:
    session.add(
        Room(
            room_number=1,
            name="Vaccines A",
            min_c=2.0,
            max_c=8.0,
            primary_contact=PRIMARY,
            backup_contact=BACKUP,
        )
    )
    await session.flush()
    s = Sensor(
        sensor_id="S-01-A",
        room_number=1,
        type_of_sensor="temperature",
        sensor_position="door",
    )
    session.add(s)
    await session.commit()
    await session.refresh(s)
    return s


def _message(temperature: float, sensor_id: str = "S-01-A") -> dict[str, Any]:
    return {
        "sensor_id": sensor_id,
        "type_of_sensor": "temperature",
        "room_number": 1,
        "sensor_position": "door",
        "sensor_time": datetime.now(UTC).isoformat(),
        "temperature": temperature,
    }


async def _send(
    client: AsyncClient, temperature: float, sensor_id: str = "S-01-A"
) -> None:
    response = await client.post(
        "/api/v1/readings", json=_message(temperature, sensor_id)
    )
    assert response.status_code == 201


async def _alerts(session: AsyncSession) -> list[Alert]:
    result = await session.scalars(
        select(Alert).order_by(Alert.id).execution_options(populate_existing=True)
    )
    return list(result.all())


def later(minutes: float) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=minutes)


# --- Out of range --------------------------------------------------------------


async def test_out_of_range_reading_alerts_the_primary_contact(
    client: AsyncClient, session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    await _send(client, 9.5)

    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.OUT_OF_RANGE
    assert alert.temperature == 9.5
    assert alert.primary_notified_at is not None
    assert notifier.contacts == [PRIMARY]
    assert "9.5 °C" in notifier.sent[0][1]


async def test_staying_out_of_range_is_one_alert_one_message(
    client: AsyncClient, session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    for temperature in (9.0, 9.5, 10.0):
        await _send(client, temperature)

    assert len(await _alerts(session)) == 1
    assert notifier.contacts == [PRIMARY]


async def test_back_in_range_resolves_the_alert(
    client: AsyncClient, session: AsyncSession, sensor: Sensor
) -> None:
    await _send(client, 9.0)
    await _send(client, 8.0)  # the edge is safe

    [alert] = await _alerts(session)
    assert alert.resolved_at is not None


async def test_in_range_reading_raises_nothing(
    client: AsyncClient, session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    await _send(client, 5.0)
    assert await _alerts(session) == []
    assert notifier.sent == []


async def test_unregistered_sensor_is_stored_but_raises_nothing(
    client: AsyncClient, session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    await _send(client, 30.0, sensor_id="S-UNKNOWN")
    assert await _alerts(session) == []


async def test_room_range_is_per_room(
    client: AsyncClient, session: AsyncSession, sensor: Sensor
) -> None:
    room = await session.get(Room, 1)
    assert room is not None
    room.min_c, room.max_c = -25.0, -18.0  # a freezer
    await session.commit()

    await _send(client, -20.0)
    assert await _alerts(session) == []
    await _send(client, 5.0)
    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.OUT_OF_RANGE


# --- Silence (the checker) -------------------------------------------------------


async def test_checker_alerts_when_a_sensor_goes_silent(
    client: AsyncClient, session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    await _send(client, 5.0)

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
    await check_all(session, notifier, sensor.created_at + timedelta(minutes=11))
    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.SENSOR_SILENT


async def test_a_new_reading_resolves_silence(
    client: AsyncClient, session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    await check_all(session, notifier, sensor.created_at + timedelta(minutes=11))
    await _send(client, 5.0)

    [alert] = await _alerts(session)
    assert alert.resolved_at is not None


# --- Escalation ------------------------------------------------------------------


@pytest.fixture
def no_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests jump the clock ahead; keep the sensor from also going silent."""
    monkeypatch.setattr(settings, "STALE_AFTER_MINUTES", 24 * 60)


async def test_unacknowledged_alert_escalates_to_backup_once(
    client: AsyncClient,
    session: AsyncSession,
    sensor: Sensor,
    notifier: FakeNotifier,
    no_silence: None,
) -> None:
    await _send(client, 9.5)

    await check_all(session, notifier, later(10))
    assert notifier.contacts == [PRIMARY]  # not yet

    await check_all(session, notifier, later(16))
    await check_all(session, notifier, later(30))
    assert notifier.contacts == [PRIMARY, BACKUP]
    assert notifier.sent[1][1].startswith("ESCALATED")

    proof = (await session.scalars(select(AlertNotification))).all()
    assert [(n.contact_role, n.contact) for n in proof] == [
        ("primary", PRIMARY),
        ("backup", BACKUP),
    ]


async def test_acknowledged_alert_is_not_escalated(
    client: AsyncClient,
    session: AsyncSession,
    sensor: Sensor,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
    no_silence: None,
) -> None:
    await _send(client, 9.5)
    [alert] = await _alerts(session)

    response = await client.post(
        f"/api/v1/alerts/{alert.id}/acknowledge", headers=admin_headers
    )
    assert response.status_code == 200
    assert response.json()["acknowledged_at"] is not None

    await check_all(session, notifier, later(60))
    assert notifier.contacts == [PRIMARY]


async def test_failed_message_is_retried_by_the_checker(
    client: AsyncClient, session: AsyncSession, sensor: Sensor, notifier: FakeNotifier
) -> None:
    notifier.fail = True
    await _send(client, 9.5)  # the reading is still accepted
    [alert] = await _alerts(session)
    assert alert.primary_notified_at is None

    notifier.fail = False
    await check_all(session, notifier, later(1))
    assert notifier.contacts == [PRIMARY]


# --- Admin views -----------------------------------------------------------------


async def test_admin_lists_open_alerts_and_their_notifications(
    client: AsyncClient,
    session: AsyncSession,
    sensor: Sensor,
    admin_headers: dict[str, str],
) -> None:
    await _send(client, 9.5)

    alerts = (await client.get("/api/v1/alerts", headers=admin_headers)).json()
    assert [a["kind"] for a in alerts] == ["out_of_range"]

    sent = (
        await client.get(
            f"/api/v1/alerts/{alerts[0]['id']}/notifications", headers=admin_headers
        )
    ).json()
    assert [(n["contact_role"], n["contact"]) for n in sent] == [("primary", PRIMARY)]


async def test_acknowledge_unknown_alert_is_404(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.post(
        "/api/v1/alerts/999/acknowledge", headers=admin_headers
    )
    assert response.status_code == 404
