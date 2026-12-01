import logging

from fastapi import APIRouter, status

from app.api.v1.readings.schemas import ReadingIn, ReadingOut
from app.db.dependency import SessionDep
from app.models.model import SensorReading
from app.service.readings.service import store_reading

logger = logging.getLogger(__name__)

READINGS_ROUTER = APIRouter(prefix="/api/v1/readings", tags=["readings"])


@READINGS_ROUTER.post(
    "", status_code=status.HTTP_201_CREATED, response_model=ReadingOut
)
async def receive_reading(reading: ReadingIn, session: SessionDep) -> SensorReading:
    saved = await store_reading(session, reading)
    logger.info(
        "stored reading id=%s sensor=%s room=%s temp=%s",
        saved.id,
        saved.sensor_id,
        saved.room_number,
        saved.temperature,
    )
    # TODO: check the range rule (R4).
    return saved
