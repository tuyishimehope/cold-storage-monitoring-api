"""Is the system working? Checker heartbeat, readiness and metrics."""

from datetime import datetime, timedelta

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.models.model import Alert, Sensor, SensorReading, SystemStatus


async def record_checker_run(
    session: AsyncSession, now: datetime, error: str | None
) -> None:
    """The checker's heartbeat: written after every run, failed or not."""
    await session.execute(
        insert(SystemStatus)
        .values(id=1, checker_last_run_at=now, checker_last_error=error)
        .on_conflict_do_update(
            index_elements=["id"],
            set_={"checker_last_run_at": now, "checker_last_error": error},
        )
    )
    await session.commit()


async def checker_status(
    session: AsyncSession, now: datetime
) -> tuple[bool, datetime | None, str | None]:
    """(alive, last run, last error). Dead when it hasn't run for
    CHECKER_STALE_AFTER_SECONDS: then silent sensors go unnoticed."""
    row = await session.get(SystemStatus, 1, populate_existing=True)
    last = row.checker_last_run_at if row else None
    error = row.checker_last_error if row else None
    alive = last is not None and now - last <= timedelta(
        seconds=settings.CHECKER_STALE_AFTER_SECONDS
    )
    return alive and error is None, last, error


async def database_ready(session: AsyncSession) -> bool:
    try:
        await session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def metrics_text(session: AsyncSession, now: datetime) -> str:
    """Prometheus text format, computed from the database so every API
    worker and the checker report the same numbers."""
    recent = await session.scalar(
        select(func.count(SensorReading.id)).where(
            SensorReading.received_at >= now - timedelta(minutes=5)
        )
    )
    open_alerts: dict[str, int] = {
        str(kind): count
        for kind, count in (
            await session.execute(
                select(Alert.kind, func.count())
                .where(Alert.resolved_at.is_(None))
                .group_by(Alert.kind)
            )
        ).all()
    }
    active_sensors = await session.scalar(
        select(func.count()).select_from(Sensor).where(Sensor.deactivated_at.is_(None))
    )
    status = await session.get(SystemStatus, 1, populate_existing=True)
    failures = status.send_failures_total if status else 0
    last_run = status.checker_last_run_at if status else None
    age = (now - last_run).total_seconds() if last_run else -1

    lines = [
        "# HELP coldstorage_readings_last_5m Readings received in the last 5 minutes.",
        "# TYPE coldstorage_readings_last_5m gauge",
        f"coldstorage_readings_last_5m {recent or 0}",
        "# HELP coldstorage_open_alerts Alerts not yet resolved, by kind.",
        "# TYPE coldstorage_open_alerts gauge",
    ]
    for kind in ("out_of_range", "sensor_silent"):
        lines.append(
            f'coldstorage_open_alerts{{kind="{kind}"}} {open_alerts.get(kind, 0)}'
        )
    lines += [
        "# HELP coldstorage_active_sensors Registered sensors in service.",
        "# TYPE coldstorage_active_sensors gauge",
        f"coldstorage_active_sensors {active_sensors or 0}",
        "# HELP coldstorage_notification_failures_total Alert messages that failed.",
        "# TYPE coldstorage_notification_failures_total counter",
        f"coldstorage_notification_failures_total {failures}",
        "# HELP coldstorage_checker_last_run_age_seconds Since the checker last ran"
        " (-1: never).",
        "# TYPE coldstorage_checker_last_run_age_seconds gauge",
        f"coldstorage_checker_last_run_age_seconds {age:.0f}",
    ]
    return "\n".join(lines) + "\n"
