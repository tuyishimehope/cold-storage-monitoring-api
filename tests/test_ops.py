"""Readiness, the checker heartbeat, metrics, reading partitions and
archiving old months."""

import csv
import gzip
import hashlib
import io
from collections.abc import AsyncGenerator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

import app.checker.__main__ as checker
from app.models import SensorReading, UserAccount
from app.service.errors import ConflictError, InvalidRequestError, NotFoundError
from app.service.ops.service import record_checker_run
from app.service.retention.service import (
    archive_month,
    archived_name,
    ensure_partitions,
    partition_name,
)
from tests.conftest import (
    TEST_DB_URL,
    FakeNotifier,
    add_room,
    add_sensor,
    post_reading,
)

pytestmark = pytest.mark.anyio


async def test_ready(client: AsyncClient) -> None:
    response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


async def test_health_needs_nothing(client: AsyncClient) -> None:
    assert (await client.get("/health")).json() == {"status": "live"}


# --- Checker heartbeat ----------------------------------------------------------------


async def test_checker_down_until_it_runs(
    client: AsyncClient, session: AsyncSession
) -> None:
    response = await client.get("/health/checker")
    assert response.status_code == 503
    assert response.json()["last_run_at"] is None

    await record_checker_run(session, datetime.now(UTC), None)

    response = await client.get("/health/checker")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


async def test_checker_down_when_stale(
    client: AsyncClient, session: AsyncSession
) -> None:
    await record_checker_run(session, datetime.now(UTC) - timedelta(minutes=10), None)
    assert (await client.get("/health/checker")).status_code == 503


async def test_checker_down_when_its_last_run_failed(
    client: AsyncClient, session: AsyncSession
) -> None:
    await record_checker_run(session, datetime.now(UTC), "OperationalError: boom")

    response = await client.get("/health/checker")

    assert response.status_code == 503
    assert response.json()["last_error"] == "OperationalError: boom"


@pytest.fixture
async def checker_sessions(monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[None]:
    """Point the checker at the test database."""
    engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)
    monkeypatch.setattr(
        checker, "SessionLocal", async_sessionmaker(engine, expire_on_commit=False)
    )
    yield
    await engine.dispose()


async def test_checker_run_records_heartbeat_and_partitions(
    client: AsyncClient,
    session: AsyncSession,
    checker_sessions: None,
    notifier: FakeNotifier,
) -> None:
    checked = await checker.run_once(notifier, last_partition_check=None)

    assert checked is not None
    assert (await client.get("/health/checker")).status_code == 200
    this_month = date.today().replace(day=1)
    found = await session.scalar(
        text("SELECT to_regclass(:n)::text"), {"n": partition_name(this_month)}
    )
    assert found == partition_name(this_month)


async def test_checker_failure_is_reported(
    client: AsyncClient,
    checker_sessions: None,
    notifier: FakeNotifier,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(*_args: object) -> int:
        raise RuntimeError("database went away")

    monkeypatch.setattr(checker, "check_all", broken)

    await checker.run_once(notifier, last_partition_check=datetime.now(UTC))

    response = await client.get("/health/checker")
    assert response.status_code == 503
    assert response.json()["last_error"] == "RuntimeError: database went away"


# --- Metrics --------------------------------------------------------------------------


def _metric(body: str, name: str) -> float:
    for line in body.splitlines():
        if line.startswith(name + " "):
            return float(line.split()[-1])
    raise AssertionError(f"{name} not in metrics")


async def test_metrics(
    client: AsyncClient, session: AsyncSession, notifier: FakeNotifier
) -> None:
    await add_room(session, 1)
    _, key = await add_sensor(session, "S-1")
    await add_sensor(session, "S-2")
    notifier.fail = True
    await post_reading(client, key, "S-1", 12.0)  # opens an alert; send fails

    response = await client.get("/metrics")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    body = response.text
    assert _metric(body, "coldstorage_readings_last_5m") == 1
    assert _metric(body, 'coldstorage_open_alerts{kind="out_of_range"}') == 1
    assert _metric(body, 'coldstorage_open_alerts{kind="sensor_silent"}') == 0
    assert _metric(body, "coldstorage_active_sensors") == 2
    assert _metric(body, "coldstorage_notification_failures_total") == 1
    assert _metric(body, "coldstorage_checker_last_run_age_seconds") == -1


# --- Partitions and archiving ---------------------------------------------------------


async def test_ensure_partitions_creates_upcoming_months_once(
    session: AsyncSession,
) -> None:
    now = datetime(2031, 11, 20, tzinfo=UTC)

    created = await ensure_partitions(session, now)

    assert created == [
        "sensor_reading_y2031m11",
        "sensor_reading_y2031m12",
        "sensor_reading_y2032m01",
    ]
    assert await ensure_partitions(session, now) == []


async def test_readings_land_in_their_month(session: AsyncSession) -> None:
    await ensure_partitions(session, datetime(2031, 5, 1, tzinfo=UTC), months_ahead=0)
    await add_room(session, 1)
    await add_sensor(session, "S-1")
    moment = datetime(2031, 5, 10, tzinfo=UTC)
    session.add(_reading(moment, 5.0))
    await session.commit()

    in_partition = await session.scalar(
        text("SELECT count(*) FROM sensor_reading_y2031m05")
    )
    assert in_partition == 1


def _reading(moment: datetime, value: float) -> SensorReading:
    return SensorReading(
        sensor_id="S-1",
        type_of_sensor="temperature",
        room_number=1,
        sensor_position="door",
        sensor_time=moment,
        temperature=value,
        raw_temperature=value,
        received_at=moment,
    )


OCTOBER = date(2026, 10, 1)


@pytest.fixture
async def october(session: AsyncSession) -> None:
    """Readings in October 2026 (in their own partition) and November."""
    await ensure_partitions(session, datetime(2026, 10, 1, tzinfo=UTC), months_ahead=1)
    await add_room(session, 1)
    await add_sensor(session, "S-1")
    start = datetime(2026, 10, 1, tzinfo=UTC)
    session.add_all(
        [_reading(start + timedelta(days=d), 4.0 + d / 10) for d in range(31)]
        + [_reading(datetime(2026, 11, 3, tzinfo=UTC), 5.0)]
    )
    await session.commit()


async def test_archive_month(
    client: AsyncClient,
    session: AsyncSession,
    october: None,
    admin: UserAccount,
    admin_headers: dict[str, str],
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 4, tzinfo=UTC)

    archive = await archive_month(session, OCTOBER, tmp_path, admin, now)

    # The file: every October reading, and the recorded checksum.
    path = Path(archive.file_path)
    assert path.parent == tmp_path
    assert archive.sha256 == hashlib.sha256(path.read_bytes()).hexdigest()
    rows = list(
        csv.DictReader(io.StringIO(gzip.decompress(path.read_bytes()).decode()))
    )
    assert archive.row_count == len(rows) == 31
    assert rows[0]["received_at"] == "2026-10-01T00:00:00+00:00"

    # Nothing deleted: the rows moved to a detached table.
    kept = await session.scalar(text(f"SELECT count(*) FROM {archived_name(OCTOBER)}"))
    assert kept == 31
    live = (await session.scalars(select(SensorReading))).all()
    assert [r.received_at.month for r in live] == [11]

    # History says the month is in the archive.
    history = await client.get(
        "/api/v1/rooms/1/readings",
        params={
            "start": "2026-10-15T00:00:00+00:00",
            "end": "2026-11-15T00:00:00+00:00",
        },
        headers=admin_headers,
    )
    assert history.json()["archived_months"] == ["2026-10-01"]
    assert len(history.json()["readings"]) == 1

    listed = (await client.get("/api/v1/admin/archives", headers=admin_headers)).json()
    assert [(a["month"], a["row_count"]) for a in listed] == [("2026-10-01", 31)]
    audit = (await client.get("/api/v1/admin/audit", headers=admin_headers)).json()
    assert audit[0]["action"] == "readings.archive"
    assert audit[0]["target_id"] == "2026-10"


async def test_archive_is_refused_twice_and_for_open_months(
    session: AsyncSession, october: None, tmp_path: Path
) -> None:
    now = datetime(2026, 12, 4, tzinfo=UTC)
    await archive_month(session, OCTOBER, tmp_path, None, now)

    with pytest.raises(ConflictError):
        await archive_month(session, OCTOBER, tmp_path, None, now)
    with pytest.raises(InvalidRequestError):
        await archive_month(session, date(2026, 12, 1), tmp_path, None, now)
    with pytest.raises(NotFoundError):  # September has no partition
        await archive_month(session, date(2026, 9, 1), tmp_path, None, now)


async def test_archive_file_has_no_timestamp(
    session: AsyncSession, october: None, tmp_path: Path
) -> None:
    """No write time in the gzip header: the same rows always give the same
    bytes, so the checksum can be checked later by exporting them again."""
    archive = await archive_month(
        session, OCTOBER, tmp_path / "a", None, datetime(2026, 12, 4, tzinfo=UTC)
    )
    first = Path(archive.file_path).read_bytes()
    assert gzip.decompress(first)  # a valid file
    assert first[4:8] == b"\x00\x00\x00\x00"  # no timestamp in the gzip header
