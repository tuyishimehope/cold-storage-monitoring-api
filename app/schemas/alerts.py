from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.models.model import AlertKind, NotificationPurpose


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sensor_id: str
    room_number: int
    kind: AlertKind
    temperature: float | None
    opened_at: datetime
    first_notified_at: datetime | None
    last_escalated_at: datetime | None
    last_reminder_at: datetime | None
    resolution_notified_at: datetime | None
    acknowledged_at: datetime | None
    acknowledged_by: int | None
    acknowledged_by_contact: str | None
    resolved_at: datetime | None
    worst_value: float | None
    degree_minutes: float | None


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    alert_id: int
    purpose: NotificationPurpose
    room_contact_id: int | None
    contact: str
    message: str
    sent_at: datetime


class NoteIn(BaseModel):
    text: Annotated[str, Field(min_length=1, max_length=4000)]


class AlertNoteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    alert_id: int
    author_id: int
    text: str
    created_at: datetime
