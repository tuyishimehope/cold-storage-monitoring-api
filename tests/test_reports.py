"""Batch reports, the client's alerts, summarised history, CSV export and the
all-rooms overview."""

import csv
import io
from datetime import UTC, datetime, timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.db.dependency
from app.main import app as api
from app.models import (
    Alert,
    AlertKind,
    AlertNote,
    AlertNotification,
    Batch,
    NotificationPurpose,
    SensorReading,
    UserAccount,
)
from tests.conftest import (
    PRIMARY,
    TEST_DB_URL,
    add_room,
    add_sensor,
    bearer,
    make_client_user,
    post_reading,
)

pytestmark = pytest.mark.anyio

T0 = datetime(2026, 11, 2, 0, 0, tzinfo=UTC)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def _reading(
    hours: float, value: float, room_number: int = 1, kind: str = "temperature"
) -> SensorReading:
    return SensorReading(
        sensor_id=f"S-{room_number}" if kind == "temperature" else f"H-{room_number}",
        type_of_sensor=kind,
        room_number=room_number,
        sensor_position="door",
        sensor_time=at(hours),
        temperature=value,
        raw_temperature=value,
        received_at=at(hours),
    )


@pytest.fixture
async def story(session: AsyncSession, admin: UserAccount) -> tuple[UserAccount, int]:
    """Room 1 for 8 hours with one excursion at hour 3, a batch there from
    hour 1 to hour 5, and noise in room 2. Returns the client user and the
    batch id."""
    await add_room(session, 1)
    await add_room(session, 2)
    await add_sensor(session, "S-1", room_number=1)
    await add_sensor(session, "H-1", room_number=1, type_of_sensor="humidity")
    await add_sensor(session, "S-2", room_number=2)
    temps = [5, 5, 5, 12, 5, 5, 5, 5]
    session.add_all(
        [_reading(h, v) for h, v in enumerate(temps)]
        + [_reading(h, 60, kind="humidity") for h in range(8)]
        + [_reading(h, 30, room_number=2) for h in range(8)]
    )
    excursion = Alert(
        sensor_id="S-1",
        room_number=1,
        kind=AlertKind.OUT_OF_RANGE,
        temperature=12,
        opened_at=at(3),
        resolved_at=at(4),
        first_notified_at=at(3),
        worst_value=12,
        degree_minutes=240,
    )
    after_batch = Alert(
        sensor_id="S-1",
        room_number=1,
        kind=AlertKind.SENSOR_SILENT,
        opened_at=at(6),
        resolved_at=at(6.5),
    )
    other_room = Alert(
        sensor_id="S-2",
        room_number=2,
        kind=AlertKind.OUT_OF_RANGE,
        temperature=30,
        opened_at=at(2),
        resolved_at=at(3),
    )
    session.add_all([excursion, after_batch, other_room])
    await session.flush()
    session.add(
        AlertNotification(
            alert_id=excursion.id,
            purpose=NotificationPurpose.ALERT,
            contact=PRIMARY,
            message="Room 1 ...",
            sent_at=at(3),
        )
    )
    session.add(
        AlertNote(
            alert_id=excursion.id,
            author_id=admin.id,
            text="Door closed, goods checked",
            created_at=at(3.5),
        )
    )
    user = await make_client_user(session, "Pharma", "staff@pharma.example")
    assert user.client_id is not None
    batch = Batch(
        client_id=user.client_id,
        room_number=1,
        label="Lot 42",
        start_at=at(1),
        end_at=at(5),
    )
    session.add(batch)
    await session.commit()
    return user, batch.id


# --- Batch report and the client's alerts ---------------------------------------------


async def test_batch_report(
    client: AsyncClient, story: tuple[UserAccount, int]
) -> None:
    user, batch_id = story

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/report", headers=bearer(user)
    )

    assert response.status_code == 200, response.text
    report = response.json()
    assert report["client_name"] == "Pharma"
    assert report["still_in_room"] is False
    # Hours 1-4 (the end is exclusive), temperature only.
    assert report["temperature"] == {
        "readings": 4,
        "min_c": 5.0,
        "max_c": 12.0,
        "average_c": 6.75,
        "range_min_c": 2.0,
        "range_max_c": 8.0,
    }
    [excursion] = report["excursions"]
    assert excursion["kind"] == "out_of_range"
    assert excursion["duration_minutes"] == 60
    assert excursion["worst_value"] == 12
    assert excursion["degree_minutes"] == 240
    assert [m["purpose"] for m in excursion["messages"]] == ["alert"]
    assert [n["text"] for n in excursion["corrective_actions"]] == [
        "Door closed, goods checked"
    ]
    assert report["time_out_of_range_minutes"] == 60
    # Who was told stays internal.
    assert PRIMARY not in response.text


async def test_batch_report_page(
    client: AsyncClient, story: tuple[UserAccount, int]
) -> None:
    user, batch_id = story

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/report.html", headers=bearer(user)
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "Lot 42" in response.text
    assert "Door closed, goods checked" in response.text


async def test_report_escapes_html(
    client: AsyncClient, session: AsyncSession, story: tuple[UserAccount, int]
) -> None:
    user, batch_id = story
    batch = await session.get(Batch, batch_id)
    assert batch is not None
    batch.label = "<script>alert(1)</script>"
    await session.commit()

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/report.html", headers=bearer(user)
    )

    assert "<script>" not in response.text
    assert "&lt;script&gt;" in response.text


async def test_client_sees_only_alerts_during_their_batch(
    client: AsyncClient, story: tuple[UserAccount, int]
) -> None:
    user, batch_id = story

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/alerts", headers=bearer(user)
    )

    assert response.status_code == 200
    assert [(a["sensor_id"], a["kind"]) for a in response.json()] == [
        ("S-1", "out_of_range")
    ]


async def test_other_clients_report_is_404(
    client: AsyncClient, session: AsyncSession, story: tuple[UserAccount, int]
) -> None:
    _, batch_id = story
    other = await make_client_user(session, "Foods", "staff@foods.example")
    for path in ("report", "report.html", "alerts", "readings.csv"):
        response = await client.get(
            f"/api/v1/me/batches/{batch_id}/{path}", headers=bearer(other)
        )
        assert response.status_code == 404, path


async def test_admin_reads_any_batch_report(
    client: AsyncClient, story: tuple[UserAccount, int], admin_headers: dict[str, str]
) -> None:
    _, batch_id = story
    response = await client.get(
        f"/api/v1/admin/batches/{batch_id}/report", headers=admin_headers
    )
    assert response.status_code == 200
    assert response.json()["batch"]["label"] == "Lot 42"


async def test_open_excursion_is_summarised_so_far(
    client: AsyncClient,
    session: AsyncSession,
    story: tuple[UserAccount, int],
) -> None:
    user, batch_id = story
    batch = await session.get(Batch, batch_id)
    assert batch is not None
    batch.end_at = None  # still in the room
    # An excursion that began at hour 7 and is still going on.
    session.add(_reading(7.5, 10.0))
    session.add(
        Alert(
            sensor_id="S-1",
            room_number=1,
            kind=AlertKind.OUT_OF_RANGE,
            temperature=10,
            opened_at=at(7.5),
        )
    )
    await session.commit()

    report = (
        await client.get(f"/api/v1/me/batches/{batch_id}/report", headers=bearer(user))
    ).json()

    assert report["still_in_room"] is True
    still_open = report["excursions"][-1]
    assert still_open["resolved_at"] is None
    assert still_open["worst_value"] == 10.0
    assert still_open["degree_minutes"] > 0


# --- Summary --------------------------------------------------------------------------


async def test_summary_per_hour_and_type(
    client: AsyncClient, story: tuple[UserAccount, int], admin_headers: dict[str, str]
) -> None:
    response = await client.get(
        "/api/v1/rooms/1/readings/summary",
        params={"start": at(2).isoformat(), "end": at(4).isoformat()},
        headers=admin_headers,
    )

    assert response.status_code == 200, response.text
    rows = [
        (r["bucket_start"], r["type_of_sensor"], r["readings"], r["max"])
        for r in response.json()["rows"]
    ]
    assert rows == [
        ("2026-11-02T02:00:00Z", "humidity", 1, 60.0),
        ("2026-11-02T02:00:00Z", "temperature", 1, 5.0),
        ("2026-11-02T03:00:00Z", "humidity", 1, 60.0),
        ("2026-11-02T03:00:00Z", "temperature", 1, 12.0),
    ]


async def test_summary_per_day(
    client: AsyncClient, story: tuple[UserAccount, int], admin_headers: dict[str, str]
) -> None:
    response = await client.get(
        "/api/v1/rooms/1/readings/summary",
        params={"bucket": "day"},
        headers=admin_headers,
    )

    rows = response.json()["rows"]
    temperature = next(r for r in rows if r["type_of_sensor"] == "temperature")
    assert temperature["readings"] == 8
    assert (temperature["min"], temperature["max"]) == (5.0, 12.0)
    assert temperature["average"] == pytest.approx(5.875)


async def test_client_summary_stays_in_the_batch(
    client: AsyncClient, story: tuple[UserAccount, int]
) -> None:
    user, batch_id = story
    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/readings/summary",
        params={"bucket": "day"},
        headers=bearer(user),
    )
    rows = response.json()["rows"]
    temperature = next(r for r in rows if r["type_of_sensor"] == "temperature")
    assert temperature["readings"] == 4  # hours 1-4


async def test_bad_bucket_is_422(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.get(
        "/api/v1/rooms/1/readings/summary",
        params={"bucket": "minute"},
        headers=admin_headers,
    )
    assert response.status_code == 422


# --- CSV ------------------------------------------------------------------------------


def _rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


async def test_room_csv(
    client: AsyncClient, story: tuple[UserAccount, int], admin_headers: dict[str, str]
) -> None:
    response = await client.get(
        "/api/v1/rooms/1/readings.csv",
        params={"start": at(3).isoformat(), "end": at(5).isoformat()},
        headers=admin_headers,
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "room-1-readings.csv" in response.headers["content-disposition"]
    rows = _rows(response.text)
    # By time, then id (the order they arrived).
    assert [(r["sensor_id"], r["temperature"]) for r in rows] == [
        ("S-1", "12.0"),
        ("H-1", "60.0"),
        ("S-1", "5.0"),
        ("H-1", "60.0"),
    ]
    assert rows[0]["received_at"] == at(3).isoformat()


async def test_batch_csv_stays_in_the_batch(
    client: AsyncClient, story: tuple[UserAccount, int]
) -> None:
    user, batch_id = story

    response = await client.get(
        f"/api/v1/me/batches/{batch_id}/readings.csv", headers=bearer(user)
    )

    assert response.status_code == 200
    rows = _rows(response.text)
    assert {r["room_number"] for r in rows} == {"1"}
    assert min(r["received_at"] for r in rows) == at(1).isoformat()
    assert max(r["received_at"] for r in rows) == at(4).isoformat()


async def test_empty_period_csv_has_the_header(
    client: AsyncClient, admin_headers: dict[str, str]
) -> None:
    response = await client.get("/api/v1/rooms/9/readings.csv", headers=admin_headers)
    assert response.status_code == 200
    assert response.text.splitlines()[0].startswith("id,received_at,")
    assert len(response.text.splitlines()) == 1


async def test_clients_cannot_export_whole_rooms(
    client: AsyncClient, story: tuple[UserAccount, int]
) -> None:
    user, _ = story
    response = await client.get("/api/v1/rooms/1/readings.csv", headers=bearer(user))
    assert response.status_code == 403


# --- Overview -------------------------------------------------------------------------


async def test_rooms_overview(
    client: AsyncClient, session: AsyncSession, admin_headers: dict[str, str]
) -> None:
    await add_room(session, 1)
    await add_room(session, 2)
    await add_room(session, 3)  # no sensors
    _, key1 = await add_sensor(session, "S-1", room_number=1)
    _, key2 = await add_sensor(session, "S-2", room_number=2)
    await post_reading(client, key1, "S-1", 5.0)
    await post_reading(client, key2, "S-2", 12.0, room_number=2)

    response = await client.get("/api/v1/rooms", headers=admin_headers)

    assert response.status_code == 200
    rooms = {r["room_number"]: r for r in response.json()}
    assert (rooms[1]["status"], rooms[1]["open_alerts"]) == ("ok", {})
    assert (rooms[2]["status"], rooms[2]["open_alerts"]) == (
        "out_of_range",
        {"out_of_range": 1},
    )
    assert rooms[3]["status"] == "no_recent_data"
    assert rooms[2]["name"] == "Room 2"
    assert rooms[2]["sensors"][0]["unit"] == "°C"


async def test_overview_is_for_admins(
    client: AsyncClient, session: AsyncSession
) -> None:
    user = await make_client_user(session, "Pharma", "staff@pharma.example")
    response = await client.get("/api/v1/rooms", headers=bearer(user))
    assert response.status_code == 403


async def test_csv_streams_with_the_request_session(
    session: AsyncSession,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the test's session override: the request's own session must
    stay open while the response streams (more rows than one fetch)."""
    await add_room(session, 1)
    await add_sensor(session, "S-1")
    session.add_all([_reading(h / 60, 5.0) for h in range(2500)])
    await session.commit()

    engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)
    monkeypatch.setattr(app.db.dependency, "SessionLocal", async_sessionmaker(engine))
    try:
        async with AsyncClient(
            transport=ASGITransport(app=api), base_url="http://test"
        ) as plain:
            response = await plain.get(
                "/api/v1/rooms/1/readings.csv", headers=admin_headers
            )
    finally:
        await engine.dispose()

    assert response.status_code == 200
    assert len(response.text.splitlines()) == 2501
