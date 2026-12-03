from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.model import AlertKind, ContactRole


class AlertOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    sensor_id: str
    room_number: int
    kind: AlertKind
    temperature: float | None
    opened_at: datetime
    primary_notified_at: datetime | None
    backup_notified_at: datetime | None
    acknowledged_at: datetime | None
    acknowledged_by: int | None
    resolved_at: datetime | None


class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    alert_id: int
    contact_role: ContactRole
    contact: str
    message: str
    sent_at: datetime
