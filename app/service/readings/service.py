from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Sensor, SensorReading
from app.schemas.readings import ReadingIn


async def store_reading(
    session: AsyncSession, data: ReadingIn, sensor: Sensor
) -> SensorReading:
    """Store the message as sent, plus the value corrected by the sensor's
    current calibration offset (which is kept on the row too)."""
    offset = sensor.calibration_offset_c
    reading = SensorReading(
        **data.model_dump(exclude={"temperature"}),
        raw_temperature=data.temperature,
        calibration_offset_c=offset,
        temperature=round(data.temperature + offset, 4),
    )
    session.add(reading)
    await session.commit()
    # Load received_at, which the database filled in.
    await session.refresh(reading)
    return reading
