from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel


class ReadingStatus(StrEnum):
    """Listed from least to most urgent; a room shows its most urgent sensor."""

    OK = "ok"
    NO_RECENT_DATA = "no_recent_data"
    OUT_OF_RANGE = "out_of_range"


class SensorCurrent(BaseModel):
    """The newest reading of one sensor, with its status."""

    sensor_id: str
    sensor_position: str
    temperature: float
    sensor_time: datetime
    received_at: datetime
    status: ReadingStatus


class RoomCurrent(BaseModel):
    """Current state of a room: every sensor, and the room's worst status."""

    room_number: int
    status: ReadingStatus
    checked_at: datetime
    sensors: list[SensorCurrent]
