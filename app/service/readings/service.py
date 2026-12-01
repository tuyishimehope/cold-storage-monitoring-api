from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.readings.schemas import ReadingIn
from app.models.model import SensorReading


async def store_reading(session: AsyncSession, data: ReadingIn) -> SensorReading:
    reading = SensorReading(**data.model_dump())
    session.add(reading)
    await session.commit()
    await session.refresh(reading)
    return reading
