import logging
from datetime import UTC, datetime

from fastapi import APIRouter, status

from app.api.v1.readings.schemas import ReadingIn, ReadingOut

logger = logging.getLogger(__name__)

READINGS_ROUTER = APIRouter(prefix="/api/v1/readings", tags=["readings"])


@READINGS_ROUTER.post("", status_code=status.HTTP_201_CREATED)
async def receive_reading(reading: ReadingIn) -> ReadingOut:
    # The silence rule (R5) trusts this server clock, not the sensor clock.
    received_at = datetime.now(UTC)
    logger.info(
        "reading sensor=%s room=%s temp=%s",
        reading.sensor_id,
        reading.room_number,
        reading.temperature,
    )
    # TODO: store in Postgres and check the range rule (R4).
    return ReadingOut(**reading.model_dump(), received_at=received_at)
