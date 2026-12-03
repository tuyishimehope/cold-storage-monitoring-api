"""Alert delay, quiet windows, acknowledge links, reminders, resolved
messages, excursion summaries, corrective-action notes and the audit log."""

from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Alert, AlertKind, Sensor, SensorReading, UserAccount
from app.service.alerts.service import check_all
from app.service.auth.service import create_access_token
from tests.conftest import (
    BACKUP,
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


async def _key(session: AsyncSession, delay: int = 0) -> str:
    await add_room(session, 1, alert_delay_minutes=delay)
    _, key = await add_sensor(session, "S-1")
    return key


async def _purposes(
    client: AsyncClient, alert_id: int, headers: dict[str, str]
) -> list[tuple[str, str]]:
    response = await client.get(
        f"/api/v1/alerts/{alert_id}/notifications", headers=headers
    )
    assert response.status_code == 200
    return [(n["purpose"], n["contact"]) for n in response.json()]


# --- Alert delay ----------------------------------------------------------------------


async def test_out_of_range_waits_for_the_room_delay(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    no_silence: None,
) -> None:
    key = await _key(session, delay=10)

    await post_reading(client, key, "S-1", 12.0)
    # Recorded at once, so the history shows when it started...
    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.OUT_OF_RANGE
    # ...but nobody is told until it has lasted the delay.
    assert notifier.sent == []
    await check_all(session, notifier, later(5))
    assert notifier.sent == []

    await check_all(session, notifier, later(11))
    assert notifier.contacts == [PRIMARY]


async def test_short_blip_is_recorded_but_nobody_is_told(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    no_silence: None,
) -> None:
    key = await _key(session, delay=10)

    await post_reading(client, key, "S-1", 12.0)  # door open
    await post_reading(client, key, "S-1", 5.0)  # closed again
    await check_all(session, notifier, later(30))

    [alert] = await _alerts(session)
    assert alert.resolved_at is not None
    assert alert.first_notified_at is None
    assert notifier.sent == []  # no alert, so no "resolved" either


async def test_silence_is_not_delayed(
    client: AsyncClient, session: AsyncSession, notifier: FakeNotifier
) -> None:
    key = await _key(session, delay=60)
    await post_reading(client, key, "S-1", 5.0)

    await check_all(session, notifier, later(11))  # silent for > 10 minutes

    [alert] = await _alerts(session)
    assert alert.kind == AlertKind.SENSOR_SILENT
    assert notifier.contacts == [PRIMARY]


# --- Quiet windows --------------------------------------------------------------------


def _window(**changes: Any) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "room_number": 1,
        "start_at": (now - timedelta(minutes=1)).isoformat(),
        "end_at": (now + timedelta(minutes=30)).isoformat(),
        "reason": "defrost",
        **changes,
    }


async def test_quiet_window_mutes_messages_not_alerts(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
    no_silence: None,
) -> None:
    key = await _key(session)
    response = await client.post(
        "/api/v1/admin/quiet-windows", json=_window(), headers=admin_headers
    )
    assert response.status_code == 201, response.text

    await post_reading(client, key, "S-1", 12.0)
    await check_all(session, notifier, later(20))

    assert len(await _alerts(session)) == 1  # still recorded
    assert notifier.sent == []

    # Once the window is over, the alert goes out.
    await check_all(session, notifier, later(31))
    assert notifier.contacts == [PRIMARY]


async def test_window_for_another_sensor_does_not_mute(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
) -> None:
    key = await _key(session)
    await add_sensor(session, "S-2")
    response = await client.post(
        "/api/v1/admin/quiet-windows",
        json=_window(sensor_id="S-2"),
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text

    await post_reading(client, key, "S-1", 12.0)

    assert notifier.contacts == [PRIMARY]


async def test_removed_window_no_longer_mutes(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
) -> None:
    key = await _key(session)
    window = (
        await client.post(
            "/api/v1/admin/quiet-windows", json=_window(), headers=admin_headers
        )
    ).json()
    listed = await client.get("/api/v1/admin/quiet-windows", headers=admin_headers)
    assert [w["id"] for w in listed.json()] == [window["id"]]

    response = await client.delete(
        f"/api/v1/admin/quiet-windows/{window['id']}", headers=admin_headers
    )
    assert response.status_code == 204

    listed = await client.get("/api/v1/admin/quiet-windows", headers=admin_headers)
    assert listed.json() == []
    await post_reading(client, key, "S-1", 12.0)
    assert notifier.contacts == [PRIMARY]


@pytest.mark.parametrize(
    "changes",
    [
        {"end_at": (datetime.now(UTC) - timedelta(hours=1)).isoformat()},
        {
            "repeat_daily": True,
            "end_at": (datetime.now(UTC) + timedelta(days=2)).isoformat(),
        },
        {"start_at": "2026-12-01T00:00:00"},  # no time zone
        {"reason": ""},
    ],
)
async def test_invalid_quiet_window_is_422(
    client: AsyncClient,
    session: AsyncSession,
    admin_headers: dict[str, str],
    changes: dict[str, Any],
) -> None:
    await add_room(session, 1)
    response = await client.post(
        "/api/v1/admin/quiet-windows", json=_window(**changes), headers=admin_headers
    )
    assert response.status_code == 422


# --- Acknowledge from the link --------------------------------------------------------


def _ack_path(message: str) -> str:
    url = message.split("Acknowledge: ", 1)[1].split()[0]
    return urlsplit(url).path


async def test_opening_the_link_changes_nothing(
    client: AsyncClient, session: AsyncSession, notifier: FakeNotifier
) -> None:
    key = await _key(session)
    await post_reading(client, key, "S-1", 12.0)
    path = _ack_path(notifier.sent[0][1])

    response = await client.get(path)

    assert response.status_code == 200
    assert "<form" in response.text and PRIMARY in response.text
    [alert] = await _alerts(session)
    assert alert.acknowledged_at is None


async def test_confirming_the_link_acknowledges_and_stops_escalation(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
    no_silence: None,
) -> None:
    key = await _key(session)
    await post_reading(client, key, "S-1", 12.0)

    response = await client.post(_ack_path(notifier.sent[0][1]))

    assert response.status_code == 200
    assert "Acknowledged" in response.text
    [alert] = await _alerts(session)
    assert alert.acknowledged_at is not None
    assert alert.acknowledged_by_contact == PRIMARY
    assert alert.acknowledged_by is None

    await check_all(session, notifier, later(20))  # past the escalation time
    assert notifier.contacts == [PRIMARY]  # the backup is not bothered

    audit = (await client.get("/api/v1/admin/audit", headers=admin_headers)).json()
    assert [(e["action"], e["actor_label"]) for e in audit] == [
        ("alert.acknowledge_by_link", PRIMARY)
    ]


async def test_link_after_acknowledgement_keeps_the_first(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
) -> None:
    key = await _key(session)
    await post_reading(client, key, "S-1", 12.0)
    [alert] = await _alerts(session)
    await client.post(f"/api/v1/alerts/{alert.id}/acknowledge", headers=admin_headers)

    response = await client.post(_ack_path(notifier.sent[0][1]))

    assert response.status_code == 200
    [alert] = await _alerts(session)
    assert alert.acknowledged_by is not None
    assert alert.acknowledged_by_contact is None


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_bad_link_is_400(
    client: AsyncClient, admin: UserAccount, method: str
) -> None:
    # A login token is signed with the same secret but is not an ack link.
    login_token = create_access_token(admin.id, datetime.now(UTC))
    for token in ("not-a-token", login_token):
        response = await client.request(method, f"/api/v1/alerts/ack/{token}")
        assert response.status_code == 400


# --- Reminders and resolved messages --------------------------------------------------


async def test_escalation_reminder_and_resolved(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
    admin_headers: dict[str, str],
    no_silence: None,
) -> None:
    key = await _key(session)
    await post_reading(client, key, "S-1", 12.0)
    await check_all(session, notifier, later(16))  # nobody acknowledged
    await check_all(session, notifier, later(30))  # nothing new due
    await check_all(session, notifier, later(241))  # reminder interval

    [alert] = await _alerts(session)
    assert await _purposes(client, alert.id, admin_headers) == [
        ("alert", PRIMARY),
        ("escalation", BACKUP),
        ("reminder", PRIMARY),
        ("reminder", BACKUP),
    ]
    assert notifier.sent[2][1].startswith("REMINDER")

    notifier.sent.clear()
    await post_reading(client, key, "S-1", 5.0)

    assert notifier.contacts == [PRIMARY, BACKUP]
    assert all(m.startswith("RESOLVED") for _, m in notifier.sent)
    assert all("Acknowledge" not in m for _, m in notifier.sent)
    [alert] = await _alerts(session)
    assert alert.resolution_notified_at is not None

    # Said once only.
    await check_all(session, notifier, later(300))
    assert len(notifier.sent) == 2


async def test_failed_resolved_message_is_retried(
    client: AsyncClient,
    session: AsyncSession,
    notifier: FakeNotifier,
) -> None:
    key = await _key(session)
    await post_reading(client, key, "S-1", 12.0)
    notifier.fail = True
    await post_reading(client, key, "S-1", 5.0)
    notifier.fail = False

    await check_all(session, notifier, later(1))

    assert notifier.contacts == [PRIMARY, PRIMARY]
    assert notifier.sent[1][1].startswith("RESOLVED")


# --- Excursion summary ----------------------------------------------------------------


async def test_resolved_alert_has_worst_value_and_degree_minutes(
    session: AsyncSession, notifier: FakeNotifier
) -> None:
    await add_room(session, 1, min_c=2, max_c=8)
    sensor, _ = await add_sensor(session, "S-1")
    t0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
    db_sensor = await session.get(Sensor, sensor.sensor_id)
    assert db_sensor is not None
    db_sensor.active_since = t0 - timedelta(hours=1)
    await session.commit()

    async def reading(minute: int, value: float) -> None:
        at = t0 + timedelta(minutes=minute)
        session.add(
            SensorReading(
                sensor_id="S-1",
                type_of_sensor="temperature",
                room_number=1,
                sensor_position="door",
                sensor_time=at,
                temperature=value,
                raw_temperature=value,
                received_at=at,
            )
        )
        await session.commit()
        await check_all(session, notifier, at)

    await reading(0, 12.0)  # 4 above for 10 minutes
    await reading(10, 14.0)  # 6 above for 10 minutes
    await reading(20, 5.0)

    [alert] = await _alerts(session)
    assert alert.opened_at == t0
    assert alert.resolved_at == t0 + timedelta(minutes=20)
    assert alert.worst_value == 14.0
    assert alert.degree_minutes == pytest.approx(100.0)
    assert "Worst value 14.0" in notifier.sent[-1][1]


# --- Notes ----------------------------------------------------------------------------


async def test_corrective_action_notes(
    client: AsyncClient,
    session: AsyncSession,
    admin: UserAccount,
    admin_headers: dict[str, str],
) -> None:
    key = await _key(session)
    await post_reading(client, key, "S-1", 12.0)
    [alert] = await _alerts(session)

    response = await client.post(
        f"/api/v1/alerts/{alert.id}/notes",
        json={"text": "Goods moved to room 3"},
        headers=admin_headers,
    )
    assert response.status_code == 201, response.text
    empty = await client.post(
        f"/api/v1/alerts/{alert.id}/notes", json={"text": ""}, headers=admin_headers
    )
    assert empty.status_code == 422
    missing = await client.post(
        "/api/v1/alerts/999/notes", json={"text": "x"}, headers=admin_headers
    )
    assert missing.status_code == 404

    notes = (
        await client.get(f"/api/v1/alerts/{alert.id}/notes", headers=admin_headers)
    ).json()
    assert [(n["text"], n["author_id"]) for n in notes] == [
        ("Goods moved to room 3", admin.id)
    ]


# --- Audit log ------------------------------------------------------------------------


async def test_admin_actions_are_audited(
    client: AsyncClient, admin: UserAccount, admin_headers: dict[str, str]
) -> None:
    room = {
        "room_number": 1,
        "name": "Vaccines",
        "contacts": [
            {"name": "Ops", "address": PRIMARY},
            {"name": "Manager", "address": BACKUP},
        ],
    }
    assert (
        await client.post("/api/v1/admin/rooms", json=room, headers=admin_headers)
    ).status_code == 201
    sensor = {
        "sensor_id": "S-1",
        "room_number": 1,
        "type_of_sensor": "temperature",
        "sensor_position": "door",
    }
    assert (
        await client.post("/api/v1/admin/sensors", json=sensor, headers=admin_headers)
    ).status_code == 201
    await client.post("/api/v1/admin/sensors/S-1/deactivate", headers=admin_headers)

    events = (await client.get("/api/v1/admin/audit", headers=admin_headers)).json()
    # Newest first.
    assert [(e["action"], e["target_id"]) for e in events] == [
        ("sensor.deactivate", "S-1"),
        ("sensor.create", "S-1"),
        ("room.create", "1"),
    ]
    assert {e["actor_id"] for e in events} == {admin.id}
    # The key itself never ends up in the log.
    assert all("api_key" not in str(e["details"]) for e in events)

    filtered = await client.get(
        "/api/v1/admin/audit",
        params={"target_type": "sensor", "target_id": "S-1"},
        headers=admin_headers,
    )
    assert {e["action"] for e in filtered.json()} == {
        "sensor.create",
        "sensor.deactivate",
    }
