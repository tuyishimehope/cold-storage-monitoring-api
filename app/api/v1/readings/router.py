import logging
from datetime import UTC, datetime

from fastapi import APIRouter, status

from app.api.v1.alerts.dependency import NotifierDep
from app.db.dependency import SessionDep
from app.schemas.readings import ReadingIn, ReadingOut
from app.service.alerts.service import check_sensor
from app.service.readings.service import store_reading

logger = logging.getLogger(__name__)

READINGS_ROUTER = APIRouter(prefix="/api/v1/readings", tags=["readings"])


@READINGS_ROUTER.post("", status_code=status.HTTP_201_CREATED)
async def receive_reading(
    reading: ReadingIn, session: SessionDep, notifier: NotifierDep
) -> ReadingOut:
    saved = await store_reading(session, reading)
    # Copied now: a rollback below would expire the ORM object.
    out = ReadingOut.model_validate(saved)
    logger.info(
        "stored reading id=%s sensor=%s room=%s temp=%s",
        saved.id,
        saved.sensor_id,
        saved.room_number,
        saved.temperature,
    )
    # R4: alert at once if out of range. The reading is already stored, so a
    # failure here must not fail the request; the checker repeats this check.
    try:
        await check_sensor(session, out.sensor_id, notifier, datetime.now(UTC))
    except Exception:
        await session.rollback()
        logger.exception("alert check failed for reading id=%s", out.id)
    return out
