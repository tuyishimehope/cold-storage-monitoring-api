"""Test setup: a separate "<db>_test" database on the same Postgres server.

Needs Postgres running (`docker compose up -d postgres`). The real database
is never touched.
"""

import asyncio
from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.config.settings import settings
from app.db.base import Base
from app.db.dependency import get_db_session
from app.main import app
from app.models import SensorReading  # noqa: F401  -- registers the table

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
        await conn.execute(text("TRUNCATE sensor_reading RESTART IDENTITY"))
    await engine.dispose()


@pytest.fixture
async def client(session: AsyncSession) -> AsyncGenerator[AsyncClient]:
    """HTTP client for the app, using the test session instead of the real DB."""

    async def _session_override() -> AsyncGenerator[AsyncSession]:
        yield session

    app.dependency_overrides[get_db_session] = _session_override
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c
    app.dependency_overrides.clear()
