from datetime import datetime

from pydantic import BaseModel

from app.models.model import AlertKind, NotificationPurpose
from app.schemas.admin import BatchOut


class NoteOut(BaseModel):
    text: str
    created_at: datetime


class MessageSent(BaseModel):
    """That someone was told, and when (addresses stay internal)."""

    purpose: NotificationPurpose
    sent_at: datetime


class ExcursionOut(BaseModel):
    """An alert in the batch's room while the batch was there."""

    alert_id: int
    sensor_id: str
    type_of_sensor: str
    kind: AlertKind
    opened_at: datetime
    resolved_at: datetime | None  # None: still going on
    duration_minutes: float
    # Out of range only: the worst value and how far outside for how long
    # (computed up to now while still open).
    worst_value: float | None
    degree_minutes: float | None
    acknowledged_at: datetime | None
    messages: list[MessageSent]
    corrective_actions: list[NoteOut]


class TemperatureStats(BaseModel):
    readings: int
    min_c: float | None
    max_c: float | None
    average_c: float | None
    range_min_c: float
    range_max_c: float


class BatchReport(BaseModel):
    """What happened to a batch's room while the batch was in it."""

    batch: BatchOut
    client_name: str
    room_name: str
    period_start: datetime
    period_end: datetime
    still_in_room: bool
    generated_at: datetime
    temperature: TemperatureStats
    excursions: list[ExcursionOut]
    time_out_of_range_minutes: float
