from datetime import datetime

from sqlalchemy import DateTime, Index, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SensorReading(Base):
    """One stored sensor message. Rows are never edited or deleted (proof rule)."""

    __tablename__ = "sensor_reading"

    id: Mapped[int] = mapped_column(primary_key=True)
    sensor_id: Mapped[str]
    type_of_sensor: Mapped[str]
    room_number: Mapped[int]
    sensor_position: Mapped[str]
    sensor_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    temperature: Mapped[float]
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        Index("ix_sensor_reading_sensor_id_received_at", "sensor_id", "received_at"),
        Index(
            "ix_sensor_reading_room_number_sensor_time", "room_number", "sensor_time"
        ),
    )
