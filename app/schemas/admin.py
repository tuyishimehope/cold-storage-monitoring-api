from datetime import date, datetime, time
from typing import Annotated, Any, Self

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    model_validator,
)

from app.config.settings import settings
from app.service.alerts.notifier import channel_for

NonEmpty = Annotated[str, Field(min_length=1)]
Finite = Annotated[float, Field(allow_inf_nan=False)]
Password = Annotated[str, Field(min_length=12)]


def _valid_address(address: str) -> str:
    channel_for(address)  # ValueError -> 422
    return address


ContactAddress = Annotated[str, AfterValidator(_valid_address)]


# --- Clients and logins ------------------------------------------------------


class ClientIn(BaseModel):
    """A new client, with the first login of its staff (who may then add
    their colleagues)."""

    name: NonEmpty
    email: EmailStr
    password: Password


class ClientOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    email: str
    created_at: datetime


class ClientUserIn(BaseModel):
    email: EmailStr
    password: Password
    can_manage_users: bool = False


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    role: str
    client_id: int | None
    is_active: bool
    can_manage_users: bool
    created_at: datetime


# --- Rooms -------------------------------------------------------------------


class ContactIn(BaseModel):
    """Someone to tell about alerts. Contacts are told in list order; one on
    duty is preferred over one who isn't."""

    name: NonEmpty
    address: ContactAddress  # email, +E.164 phone, or https:// webhook
    days: list[Annotated[int, Field(ge=0, le=6)]] = Field(
        default_factory=lambda: list(range(7)), min_length=1
    )  # 0 = Monday
    on_duty_from: time | None = None  # site time; none = all day
    on_duty_to: time | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.on_duty_from is None) != (self.on_duty_to is None):
            raise ValueError("give both on_duty_from and on_duty_to, or neither")
        if self.on_duty_from is not None and self.on_duty_from == self.on_duty_to:
            raise ValueError("on_duty_from and on_duty_to must differ")
        if len(set(self.days)) != len(self.days):
            raise ValueError("days must not repeat")
        return self


def _distinct_addresses(contacts: list[ContactIn]) -> list[ContactIn]:
    addresses = [c.address for c in contacts]
    if len(set(addresses)) != len(addresses):
        raise ValueError("each contact must have a different address")
    return contacts


# At least two: someone to escalate to when the first doesn't react.
ContactList = Annotated[
    list[ContactIn], Field(min_length=2), AfterValidator(_distinct_addresses)
]


class ContactOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    position: int
    name: str
    address: str
    days: list[int]
    on_duty_from: time | None
    on_duty_to: time | None


class RoomIn(BaseModel):
    room_number: Annotated[int, Field(strict=True, ge=1)]
    name: NonEmpty
    min_c: Finite = settings.TEMP_MIN_C
    max_c: Finite = settings.TEMP_MAX_C
    alert_delay_minutes: Annotated[int, Field(ge=0, le=24 * 60)] = (
        settings.ALERT_DELAY_MINUTES
    )
    contacts: ContactList

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_c >= self.max_c:
            raise ValueError("min_c must be lower than max_c")
        return self


class RoomUpdate(BaseModel):
    name: NonEmpty | None = None
    alert_delay_minutes: Annotated[int, Field(ge=0, le=24 * 60)] | None = None


class LimitIn(BaseModel):
    """Safe range for one sensor type in a room. Either end may be open,
    except for temperature, which needs both."""

    min_value: Finite | None = None
    max_value: Finite | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.min_value is None and self.max_value is None:
            raise ValueError("give min_value, max_value, or both")
        if (
            self.min_value is not None
            and self.max_value is not None
            and self.min_value >= self.max_value
        ):
            raise ValueError("min_value must be lower than max_value")
        return self


class LimitOut(BaseModel):
    type_of_sensor: str
    min_value: float | None
    max_value: float | None


class RoomOut(BaseModel):
    room_number: int
    name: str
    min_c: float
    max_c: float
    alert_delay_minutes: int
    created_at: datetime
    contacts: list[ContactOut]
    limits: list[LimitOut]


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
    calibration_offset_c: float
    calibrated_at: datetime | None
    calibration_due_at: datetime | None


class SensorKey(BaseModel):
    """The sensor's API key. Shown only in this response: it is not stored,
    so copy it into the sensor's config now (header X-Sensor-Key)."""

    sensor: SensorOut
    api_key: str


class CalibrationIn(BaseModel):
    """Result of a calibration: added to every value the sensor sends from
    now on (past readings keep the offset they were stored with)."""

    offset_c: Annotated[float, Field(ge=-20, le=20, allow_inf_nan=False)]
    calibrated_at: AwareDatetime
    due_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.due_at is not None and self.due_at <= self.calibrated_at:
            raise ValueError("due_at must be after calibrated_at")
        return self


class SensorHealth(BaseModel):
    sensor_id: str
    room_number: int
    type_of_sensor: str
    last_seen: datetime | None
    battery_pct: float | None
    signal_dbm: float | None
    calibration_offset_c: float
    calibration_due_at: datetime | None
    silent: bool
    battery_low: bool
    calibration_overdue: bool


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


# --- Quiet windows -------------------------------------------------------------


class QuietWindowIn(BaseModel):
    room_number: int
    sensor_id: str | None = None  # None: the whole room
    start_at: AwareDatetime
    end_at: AwareDatetime
    repeat_daily: bool = False  # e.g. the defrost cycle every night
    reason: NonEmpty

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end_at <= self.start_at:
            raise ValueError("end_at must be after start_at")
        if self.repeat_daily and (self.end_at - self.start_at).total_seconds() >= (
            24 * 3600
        ):
            raise ValueError("a daily window must be shorter than a day")
        return self


class QuietWindowOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    room_number: int
    sensor_id: str | None
    start_at: datetime
    end_at: datetime
    repeat_daily: bool
    reason: str
    created_by: int | None


# --- Audit -----------------------------------------------------------------------


class AuditEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: datetime
    actor_id: int | None
    actor_label: str | None
    action: str
    target_type: str
    target_id: str
    details: dict[str, Any]


class ArchiveOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    month: date
    file_path: str
    row_count: int
    sha256: str
    detached_table: str
    archived_at: datetime
    archived_by: int | None
