"""The checker: every CHECK_INTERVAL_SECONDS, look at every active sensor.

Opens "sensor silent" alerts (a silent sensor never calls the API, so only a
timer can notice it), sends delayed, escalated, reminder and resolved
messages, and retries messages that failed. After every run it records a
heartbeat (see /health/checker), and once an hour it makes sure the reading
partitions for the coming months exist.

Run: python -m app.checker
"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from app.config.settings import settings
from app.db.engine import SessionLocal, async_engine
from app.service.alerts.notifier import Notifier, build_notifier
from app.service.alerts.service import check_all
from app.service.ops.service import record_checker_run
from app.service.retention.service import ensure_partitions

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("app.checker")

PARTITIONS_EVERY = timedelta(hours=1)


async def run_once(
    notifier: Notifier, last_partition_check: datetime | None
) -> datetime | None:
    """One tick; returns when partitions were last checked."""
    now = datetime.now(UTC)
    error: str | None = None
    async with SessionLocal() as session:
        try:
            if last_partition_check is None or now - last_partition_check >= (
                PARTITIONS_EVERY
            ):
                await ensure_partitions(session, now)
                last_partition_check = now
            sent = await check_all(session, notifier, now)
            if sent:
                logger.info("sent messages for %s alert(s)", sent)
        except Exception as e:
            await session.rollback()
            # Keep running: the database may be back on the next tick.
            logger.exception("check failed")
            error = f"{type(e).__name__}: {e}"[:500]
        try:
            await record_checker_run(session, now, error)
        except Exception:
            logger.exception("could not record the heartbeat")
    return last_partition_check


async def run_forever() -> None:
    notifier = build_notifier(settings)
    logger.info("checker started, every %ss", settings.CHECK_INTERVAL_SECONDS)
    last_partition_check: datetime | None = None
    try:
        while True:
            last_partition_check = await run_once(notifier, last_partition_check)
            await asyncio.sleep(settings.CHECK_INTERVAL_SECONDS)
    finally:
        await async_engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_forever())
