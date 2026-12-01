from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class ReadingIn(BaseModel):
    """One message from a sensor script (see "Sensor message" in the requirements)."""

    sensor_id: Annotated[str, Field(min_length=1)]
    type_of_sensor: str
    room_number: Annotated[int, Field(strict=True)]
    sensor_position: str
    sensor_time: AwareDatetime
    temperature: Annotated[float, Field(strict=True, allow_inf_nan=False)]


class ReadingOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sensor_id: str
    type_of_sensor: str
    room_number: int
    sensor_position: str
    sensor_time: datetime
    temperature: float
    received_at: datetime
