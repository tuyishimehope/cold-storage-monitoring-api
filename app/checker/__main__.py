"""The checker: every CHECK_INTERVAL_SECONDS, look at every registered sensor.

Opens "sensor silent" alerts (a silent sensor never calls the API, so only a
timer can notice it), escalates unacknowledged alerts to the backup contact,
and retries messages that failed to send.

Run: python -m app.checker
"""

import asyncio
import logging
from datetime import UTC, datetime

from app.config.settings import settings
from app.db.engine import SessionLocal, async_engine
from app.service.alerts.notifier import LogNotifier
from app.service.alerts.service import check_all

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("app.checker")


async def run_forever() -> None:
    notifier = LogNotifier()
    logger.info("checker started, every %ss", settings.CHECK_INTERVAL_SECONDS)
    try:
        while True:
            try:
                async with SessionLocal() as session:
                    sent = await check_all(session, notifier, datetime.now(UTC))
                if sent:
                    logger.info("sent %s alert message(s)", sent)
            except Exception:
                # Keep running: the database may be back on the next tick.
                logger.exception("check failed")
            await asyncio.sleep(settings.CHECK_INTERVAL_SECONDS)
    finally:
        await async_engine.dispose()


if __name__ == "__main__":
    asyncio.run(run_forever())
