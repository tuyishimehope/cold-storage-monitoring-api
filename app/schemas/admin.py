from datetime import datetime
from typing import Annotated, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    model_validator,
)

from app.config.settings import settings

NonEmpty = Annotated[str, Field(min_length=1)]
Celsius = Annotated[float, Field(allow_inf_nan=False)]


# --- Clients -----------------------------------------------------------------


class ClientIn(BaseModel):
    """A new client, with the login its staff will use to see their history."""

    name: NonEmpty
    email: EmailStr
    password: Annotated[str, Field(min_length=12)]


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    created_at: datetime


# --- Rooms -------------------------------------------------------------------


class RoomIn(BaseModel):
    room_number: Annotated[int, Field(strict=True, ge=1)]
    name: NonEmpty
    min_c: Celsius = settings.TEMP_MIN_C
    max_c: Celsius = settings.TEMP_MAX_C
    # Who is told first about an alert, and who is told if nobody reacts.
    # Free text for now (an email or phone number); the notifier decides.
    primary_contact: NonEmpty
    backup_contact: NonEmpty

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_c >= self.max_c:
            raise ValueError("min_c must be lower than max_c")
        if self.primary_contact == self.backup_contact:
            raise ValueError("backup_contact must differ from primary_contact")
        return self


class RoomOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    room_number: int
    name: str
    min_c: float
    max_c: float
    primary_contact: str
    backup_contact: str
    created_at: datetime


# --- Sensors -----------------------------------------------------------------


class SensorIn(BaseModel):
    sensor_id: NonEmpty
    room_number: Annotated[int, Field(strict=True, ge=1)]
    type_of_sensor: NonEmpty
    sensor_position: NonEmpty


class SensorOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sensor_id: str
    room_number: int
    type_of_sensor: str
    sensor_position: str
    created_at: datetime
    active_since: datetime
    deactivated_at: datetime | None
    has_api_key: bool


class SensorKey(BaseModel):
    """The sensor's API key. Shown only in this response: it is not stored,
    so copy it into the sensor's config now (header X-Sensor-Key)."""

    sensor: SensorOut
    api_key: str


# --- Batches -----------------------------------------------------------------


class BatchIn(BaseModel):
    client_id: int
    room_number: int
    label: NonEmpty
    start_at: AwareDatetime
    end_at: AwareDatetime | None = None  # None: still in the room

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end_at is not None and self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        return self


class BatchEnd(BaseModel):
    """The batch left the room at end_at."""

    end_at: AwareDatetime


class BatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    client_id: int
    room_number: int
    label: str
    start_at: datetime
    end_at: datetime | None
