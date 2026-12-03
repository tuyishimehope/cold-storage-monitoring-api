from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel


class ReadingStatus(StrEnum):
    """Listed from least to most urgent; a room shows its most urgent sensor."""

    OK = "ok"
    NO_RECENT_DATA = "no_recent_data"
    OUT_OF_RANGE = "out_of_range"


class SensorCurrent(BaseModel):
    """One active sensor's newest reading (None if it never reported), with
    its status."""

    sensor_id: str
    type_of_sensor: str
    sensor_position: str
    temperature: float | None  # the sensor's value, in its own unit
    unit: str
    sensor_time: datetime | None
    received_at: datetime | None
    status: ReadingStatus


class RoomCurrent(BaseModel):
    """Current state of a room: every active sensor, and the room's worst
    status."""

    room_number: int
    status: ReadingStatus
    checked_at: datetime
    sensors: list[SensorCurrent]


class RoomOverview(RoomCurrent):
    """A room on the overview: its current state and open alert counts."""

    name: str
    open_alerts: dict[str, int]  # alert kind -> count
