from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, Field


class ReadingIn(BaseModel):
    """One message from a sensor script (see "Sensor message" in the requirements)."""

    sensor_id: Annotated[str, Field(min_length=1)]
    type_of_sensor: str
    room_number: Annotated[int, Field(strict=True)]
    sensor_position: str
    # Must include a timezone offset, e.g. "2026-11-30T08:15:00+02:00".
    sensor_time: AwareDatetime
    # strict=True: "5.2" (text) is rejected instead of being converted (R1).
    temperature: Annotated[float, Field(strict=True, allow_inf_nan=False)]


class ReadingOut(ReadingIn):
    received_at: datetime
