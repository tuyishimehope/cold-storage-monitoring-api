"""Who is sending a reading: the sensor that owns the API key."""

from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import APIKeyHeader
from sqlalchemy import select

from app.db.dependency import SessionDep
from app.models.model import Sensor
from app.service.sensors.keys import hash_api_key

# auto_error=False: a missing key gets the same 401 as a wrong one.
_api_key_header = APIKeyHeader(name="X-Sensor-Key", auto_error=False)


async def get_sensor(
    api_key: Annotated[str | None, Depends(_api_key_header)], session: SessionDep
) -> Sensor:
    """The active sensor whose key this is. Runs before the body is validated,
    so an unknown caller gets 401 and learns nothing about the message format."""
    sensor = None
    if api_key:
        # Looked up by hash (unique index), so there is no secret comparison
        # in Python to time.
        sensor = await session.scalar(
            select(Sensor).where(
                Sensor.api_key_hash == hash_api_key(api_key),
                Sensor.deactivated_at.is_(None),
            )
        )
    if sensor is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Missing, unknown or revoked sensor key"
        )
    return sensor


AuthenticatedSensor = Annotated[Sensor, Depends(get_sensor)]
