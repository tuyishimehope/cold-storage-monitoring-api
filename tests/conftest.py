"""Test setup: a separate "<db>_test" database on the same Postgres server.

Needs Postgres running (`docker compose up -d postgres`). The real database
is never touched.
"""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.v1.alerts.dependency import get_notifier
from app.config.settings import settings
from app.db.base import Base
from app.db.dependency import get_db_session
from app.main import app
from app.models import Client, Role, Room, RoomContact, Sensor, UserAccount
from app.service.auth.service import create_access_token, hash_password
from app.service.sensors.keys import hash_api_key, new_api_key

_app_url = make_url(settings.DATABASE_URL)
TEST_DB_URL = _app_url.set(database=f"{_app_url.database}_test")


async def _create_test_database() -> None:
    # CREATE DATABASE can't run in a transaction, hence AUTOCOMMIT.
    admin = create_async_engine(
        _app_url.set(database="postgres"), isolation_level="AUTOCOMMIT"
    )
    async with admin.connect() as conn:
        exists = await conn.scalar(
            text("SELECT 1 FROM pg_database WHERE datname = :name"),
            {"name": TEST_DB_URL.database},
        )
        if not exists:
            await conn.execute(text(f'CREATE DATABASE "{TEST_DB_URL.database}"'))
    await admin.dispose()

    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        # Months archived by earlier runs are detached tables, unknown to the
        # models: drop them, then fresh tables from the models on every run.
        leftovers = await conn.scalars(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                "AND tablename LIKE 'sensor\\_reading\\_%'"
            )
        )
        for name in leftovers.all():
            await conn.execute(text(f'DROP TABLE IF EXISTS "{name}" CASCADE'))
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()


@pytest.fixture(scope="session", autouse=True)
def _test_database() -> None:
    asyncio.run(_create_test_database())


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def session() -> AsyncGenerator[AsyncSession]:
    engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)
    async with AsyncSession(engine, expire_on_commit=False) as s:
        yield s
    async with engine.begin() as conn:
        tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        # Months archived by the test: detached tables the TRUNCATE misses.
        archived = await conn.scalars(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                "AND tablename LIKE 'sensor\\_reading\\_archived\\_%'"
            )
        )
        for name in archived.all():
            await conn.execute(text(f'DROP TABLE "{name}"'))
    await engine.dispose()


@dataclass
class FakeNotifier:
    """Records messages instead of sending them; can be told to fail."""

    sent: list[tuple[str, str]] = field(default_factory=list)
    fail: bool = False

    async def send(self, contact: str, message: str) -> None:
        if self.fail:
            raise ConnectionError("notifier down")
        self.sent.append((contact, message))

    @property
    def contacts(self) -> list[str]:
        return [contact for contact, _ in self.sent]


@pytest.fixture
def notifier() -> FakeNotifier:
    return FakeNotifier()


@pytest.fixture
async def client(
    session: AsyncSession, notifier: FakeNotifier
) -> AsyncGenerator[AsyncClient]:
    """HTTP client for the app, using the test session instead of the real DB."""

    async def _session_override() -> AsyncGenerator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _session_override
    app.dependency_overrides[get_notifier] = lambda: notifier
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c
    app.dependency_overrides.clear()


PASSWORD = "correct-horse-battery"


def bearer(user: UserAccount) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {create_access_token(user.id, datetime.now(UTC))}"
    }


@pytest.fixture
async def admin(session: AsyncSession) -> UserAccount:
    user = UserAccount(
        email="admin@example.com",
        password_hash=hash_password(PASSWORD),
        role=Role.ADMIN,
    )
    session.add(user)
    await session.commit()
    return user


@pytest.fixture
def admin_headers(admin: UserAccount) -> dict[str, str]:
    return bearer(admin)


async def make_client_user(session: AsyncSession, name: str, email: str) -> UserAccount:
    company = Client(name=name)
    session.add(company)
    await session.flush()
    user = UserAccount(
        email=email,
        password_hash=hash_password(PASSWORD),
        role=Role.CLIENT,
        client_id=company.id,
    )
    session.add(user)
    await session.commit()
    return user


PRIMARY = "ops@example.com"
BACKUP = "manager@example.com"


async def add_room(
    session: AsyncSession,
    room_number: int = 1,
    min_c: float = 2.0,
    max_c: float = 8.0,
    alert_delay_minutes: int = 0,
    contacts: tuple[str, ...] = (PRIMARY, BACKUP),
) -> Room:
    """A room whose alerts go out at once (no delay) to `contacts`, in order,
    always on duty."""
    room = Room(
        room_number=room_number,
        name=f"Room {room_number}",
        min_c=min_c,
        max_c=max_c,
        alert_delay_minutes=alert_delay_minutes,
    )
    session.add(room)
    await session.flush()
    for position, address in enumerate(contacts, start=1):
        session.add(
            RoomContact(
                room_number=room_number,
                position=position,
                name=f"Contact {position}",
                address=address,
                days=list(range(7)),
            )
        )
    await session.commit()
    return room


async def add_sensor(
    session: AsyncSession,
    sensor_id: str,
    room_number: int = 1,
    position: str = "near door",
    type_of_sensor: str = "temperature",
) -> tuple[Sensor, str]:
    """A registered, active sensor and its API key."""
    key = new_api_key()
    sensor = Sensor(
        sensor_id=sensor_id,
        room_number=room_number,
        type_of_sensor=type_of_sensor,
        sensor_position=position,
        api_key_hash=hash_api_key(key),
    )
    session.add(sensor)
    await session.commit()
    await session.refresh(sensor)
    return sensor, key


@pytest.fixture
def no_silence(monkeypatch: pytest.MonkeyPatch) -> None:
    """For tests that jump the clock ahead: keep sensors from going silent."""
    monkeypatch.setattr(settings, "STALE_AFTER_MINUTES", 30 * 24 * 60)


async def post_reading(
    client: AsyncClient,
    key: str,
    sensor_id: str,
    value: float,
    room_number: int = 1,
    type_of_sensor: str = "temperature",
    **extra: object,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "sensor_id": sensor_id,
        "type_of_sensor": type_of_sensor,
        "room_number": room_number,
        "sensor_position": "near door",
        "sensor_time": datetime.now(UTC).isoformat(),
        "temperature": value,
        **extra,
    }
    response = await client.post(
        "/api/v1/readings", json=body, headers={"X-Sensor-Key": key}
    )
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


def later(minutes: float) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=minutes)
