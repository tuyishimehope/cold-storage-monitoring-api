from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import SensorReading
from app.schemas.readings import ReadingIn


async def store_reading(session: AsyncSession, data: ReadingIn) -> SensorReading:
    reading = SensorReading(**data.model_dump())
    session.add(reading)
    await session.commit()
    # Load received_at, which the database filled in.
    await session.refresh(reading)
    return reading
