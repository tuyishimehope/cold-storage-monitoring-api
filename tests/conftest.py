"""Test setup: a separate "<db>_test" database on the same Postgres server.

Needs Postgres running (`docker compose up -d postgres`). The real database
is never touched.
"""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from datetime import UTC, datetime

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
from app.models import Client, Role, Room, Sensor, UserAccount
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
        # Fresh tables from the models on every run.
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


async def add_room(
    session: AsyncSession,
    room_number: int = 1,
    min_c: float = 2.0,
    max_c: float = 8.0,
) -> Room:
    room = Room(
        room_number=room_number,
        name=f"Room {room_number}",
        min_c=min_c,
        max_c=max_c,
        primary_contact="ops@example.com",
        backup_contact="manager@example.com",
    )
    session.add(room)
    await session.commit()
    return room


async def add_sensor(
    session: AsyncSession,
    sensor_id: str,
    room_number: int = 1,
    position: str = "near door",
) -> tuple[Sensor, str]:
    """A registered, active sensor and its API key."""
    key = new_api_key()
    sensor = Sensor(
        sensor_id=sensor_id,
        room_number=room_number,
        type_of_sensor="temperature",
        sensor_position=position,
        api_key_hash=hash_api_key(key),
    )
    session.add(sensor)
    await session.commit()
    await session.refresh(sensor)
    return sensor, key
