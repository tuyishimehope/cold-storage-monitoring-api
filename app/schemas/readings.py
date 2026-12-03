from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ReadingIn(BaseModel):
    """One message from a sensor script (see "Sensor message" in the requirements).

    `temperature` is the measured value: °C for a temperature sensor, the
    sensor's own unit otherwise (e.g. %RH, or 0/1 for a door).
    """

    sensor_id: Annotated[str, Field(min_length=1)]
    type_of_sensor: str
    room_number: Annotated[int, Field(strict=True)]
    sensor_position: str
    sensor_time: AwareDatetime
    temperature: Annotated[float, Field(strict=True, allow_inf_nan=False)]
    # Optional health data, when the sensor reports it.
    battery_pct: Annotated[float, Field(ge=0, le=100)] | None = None
    signal_dbm: Annotated[float, Field(ge=-150, le=0)] | None = None


class ReadingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sensor_id: str
    type_of_sensor: str
    room_number: int
    sensor_position: str
    sensor_time: datetime
    temperature: float  # after calibration
    raw_temperature: float  # as sent
    calibration_offset_c: float
    battery_pct: float | None
    signal_dbm: float | None
    received_at: datetime
