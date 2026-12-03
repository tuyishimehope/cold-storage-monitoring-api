from datetime import date, datetime, time
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    DDL,
    JSON,
    DateTime,
    ForeignKey,
    Index,
    String,
    event,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

# --- Readings ----------------------------------------------------------------


class SensorReading(Base):
    """One stored sensor message. Rows are never edited or deleted (proof rule).

    Only an active, registered sensor can send (its API key is checked), but
    room_number and sensor_id are kept as sent, without foreign keys, so the
    record stays as received even if the sensor is later removed.

    `temperature` is the measured value after the sensor's calibration offset
    (for a humidity or door sensor it is that sensor's value, not °C);
    `raw_temperature` is exactly what the sensor sent.

    Partitioned by month on received_at (see app/service/retention), so old
    months can be archived and detached without touching a single row.
    """

    __tablename__ = "sensor_reading"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), primary_key=True
    )
    sensor_id: Mapped[str]
    type_of_sensor: Mapped[str]
    room_number: Mapped[int]
    sensor_position: Mapped[str]
    sensor_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    temperature: Mapped[float]
    raw_temperature: Mapped[float]
    calibration_offset_c: Mapped[float] = mapped_column(server_default=text("0"))
    battery_pct: Mapped[float | None]
    signal_dbm: Mapped[float | None]

    __table_args__ = (
        Index("ix_sensor_reading_sensor_id_received_at", "sensor_id", "received_at"),
        Index(
            "ix_sensor_reading_room_number_sensor_time", "room_number", "sensor_time"
        ),
        # History for a period is by server clock (received_at).
        Index(
            "ix_sensor_reading_room_number_received_at", "room_number", "received_at"
        ),
        {"postgresql_partition_by": "RANGE (received_at)"},
    )


# Readings outside every monthly partition land here. Only for create_all
# (tests); the migration creates it itself.
event.listen(
    SensorReading.__table__,
    "after_create",
    DDL(  # type: ignore[no-untyped-call]
        "CREATE TABLE sensor_reading_default PARTITION OF sensor_reading DEFAULT"
    ),
)


class ReadingArchive(Base):
    """A month of readings exported to a file and detached from the live table.
    The rows are kept (in the detached table) and the file's checksum proves
    the export is complete and unchanged."""

    __tablename__ = "reading_archive"

    id: Mapped[int] = mapped_column(primary_key=True)
    month: Mapped[date] = mapped_column(unique=True)  # first day of the month
    file_path: Mapped[str]
    row_count: Mapped[int]
    sha256: Mapped[str]
    detached_table: Mapped[str]
    archived_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    archived_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))


# --- People ------------------------------------------------------------------


class Client(Base):
    """A company that stores goods in the cold rooms."""

    __tablename__ = "client"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Role(StrEnum):
    ADMIN = "admin"
    CLIENT = "client"


class UserAccount(Base):
    """A login. A client user belongs to exactly one client; an admin to none.

    A client user with can_manage_users may add and remove their colleagues.
    An inactive login can't log in, and its tokens stop working at once.
    """

    __tablename__ = "user_account"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True)
    password_hash: Mapped[str]
    role: Mapped[Role] = mapped_column(String)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client.id"))
    is_active: Mapped[bool] = mapped_column(server_default=text("true"))
    can_manage_users: Mapped[bool] = mapped_column(server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


# --- Rooms and sensors -------------------------------------------------------


class Room(Base):
    """A cold room, with its temperature range and alert delay."""

    __tablename__ = "room"

    room_number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str]
    min_c: Mapped[float]
    max_c: Mapped[float]
    # An out-of-range value must last this long before anyone is told (a door
    # opening is a short spike, not a problem). The excursion is recorded
    # from its first reading either way.
    alert_delay_minutes: Mapped[int] = mapped_column(server_default=text("5"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class RoomLimit(Base):
    """Safe range for a sensor type other than temperature (whose range is
    on the room). Either end may be open: a door sensor has only max 0."""

    __tablename__ = "room_limit"

    room_number: Mapped[int] = mapped_column(
        ForeignKey("room.room_number"), primary_key=True
    )
    type_of_sensor: Mapped[str] = mapped_column(primary_key=True)
    min_value: Mapped[float | None]
    max_value: Mapped[float | None]


class RoomContact(Base):
    """Who to tell when something is wrong in a room, in escalation order.

    A contact is on duty on `days` (0 = Monday) between on_duty_from and
    on_duty_to, in the site's time zone (to < from crosses midnight); no hours
    means always. Replaced contacts are kept (removed_at) because the
    notification log points at them.
    """

    __tablename__ = "room_contact"

    id: Mapped[int] = mapped_column(primary_key=True)
    room_number: Mapped[int] = mapped_column(ForeignKey("room.room_number"), index=True)
    position: Mapped[int]
    name: Mapped[str]
    address: Mapped[str]  # email, +E.164 phone number, or https:// webhook
    days: Mapped[list[int]] = mapped_column(JSON)
    on_duty_from: Mapped[time | None]
    on_duty_to: Mapped[time | None]
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Sensor(Base):
    """A registered sensor. Only an active sensor may send readings, is
    watched for silence, and raises alerts."""

    __tablename__ = "sensor"

    sensor_id: Mapped[str] = mapped_column(primary_key=True)
    room_number: Mapped[int] = mapped_column(ForeignKey("room.room_number"))
    type_of_sensor: Mapped[str]
    sensor_position: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # SHA-256 of the sensor's API key; the key itself is shown once, never
    # stored. None: no key yet (the sensor can't send until one is issued).
    api_key_hash: Mapped[str | None]
    # Set when the sensor is taken out of service; None while active.
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Start of the current active period (registration or reactivation): the
    # silence check gives a sensor STALE_AFTER_MINUTES from here to report.
    active_since: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # Added to every value the sensor sends (from its last calibration).
    calibration_offset_c: Mapped[float] = mapped_column(server_default=text("0"))
    calibrated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    calibration_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def has_api_key(self) -> bool:
        return self.api_key_hash is not None

    __table_args__ = (Index("uq_sensor_api_key_hash", "api_key_hash", unique=True),)


class Batch(Base):
    """A client's goods in one room for a time span. The client may see the
    room's readings only within that span. end_at is None while still stored."""

    __tablename__ = "batch"

    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("client.id"), index=True)
    room_number: Mapped[int] = mapped_column(ForeignKey("room.room_number"))
    label: Mapped[str]
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class QuietWindow(Base):
    """A time when nobody is told about a room's (or one sensor's) alerts:
    defrost, cleaning, planned work. Alerts and excursions are still recorded;
    if one is still open when the window ends, people are told then.
    With repeat_daily the window recurs every 24 h from start_at."""

    __tablename__ = "quiet_window"

    id: Mapped[int] = mapped_column(primary_key=True)
    room_number: Mapped[int] = mapped_column(ForeignKey("room.room_number"), index=True)
    sensor_id: Mapped[str | None] = mapped_column(ForeignKey("sensor.sensor_id"))
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    repeat_daily: Mapped[bool] = mapped_column(server_default=text("false"))
    reason: Mapped[str]
    created_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


# --- Alerts ------------------------------------------------------------------


class AlertKind(StrEnum):
    OUT_OF_RANGE = "out_of_range"
    SENSOR_SILENT = "sensor_silent"


class Alert(Base):
    """A problem with one sensor, from when it starts until it is resolved.

    At most one open (unresolved) alert per sensor and kind, so a sensor that
    stays too warm raises one alert, not one per reading.
    """

    __tablename__ = "alert"

    id: Mapped[int] = mapped_column(primary_key=True)
    sensor_id: Mapped[str] = mapped_column(ForeignKey("sensor.sensor_id"))
    room_number: Mapped[int] = mapped_column(ForeignKey("room.room_number"))
    kind: Mapped[AlertKind] = mapped_column(String)
    # The value that opened an out_of_range alert.
    temperature: Mapped[float | None]
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Notification progress (see app/service/alerts/escalation.py).
    first_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_escalated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_reminder_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolution_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    # A contact who acknowledged from the link in their message.
    acknowledged_by_contact: Mapped[str | None]
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Excursion summary, filled in when an out_of_range alert resolves:
    # the value furthest outside the range, and how far outside for how long
    # (value units x minutes; °C-minutes for temperature).
    worst_value: Mapped[float | None]
    degree_minutes: Mapped[float | None]

    __table_args__ = (
        Index(
            "uq_alert_open_per_sensor_kind",
            "sensor_id",
            "kind",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )


class NotificationPurpose(StrEnum):
    ALERT = "alert"  # first message about the alert
    ESCALATION = "escalation"  # nobody acknowledged: the next contact
    REMINDER = "reminder"  # still open
    RESOLVED = "resolved"  # over


class AlertNotification(Base):
    """Proof of who was told about an alert, when, and what."""

    __tablename__ = "alert_notification"

    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alert.id"), index=True)
    purpose: Mapped[NotificationPurpose] = mapped_column(String)
    room_contact_id: Mapped[int | None] = mapped_column(ForeignKey("room_contact.id"))
    contact: Mapped[str]  # the address, as it was when sent
    message: Mapped[str]
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AlertNote(Base):
    """What was done about an alert ("goods moved to room 3"). Append-only."""

    __tablename__ = "alert_note"

    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alert.id"), index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("user_account.id"))
    text: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


# --- Operations ----------------------------------------------------------------


class AuditEvent(Base):
    """Who changed what, and when. Append-only."""

    __tablename__ = "audit_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    # Set when the actor is not a login, e.g. a contact acknowledging by link.
    actor_label: Mapped[str | None]
    action: Mapped[str]
    target_type: Mapped[str]
    target_id: Mapped[str]
    details: Mapped[dict[str, Any]] = mapped_column(JSON)

    __table_args__ = (Index("ix_audit_event_target", "target_type", "target_id"),)


class SystemStatus(Base):
    """One row (id 1): the checker's heartbeat and counters for /metrics."""

    __tablename__ = "system_status"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    checker_last_run_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    checker_last_error: Mapped[str | None]
    send_failures_total: Mapped[int] = mapped_column(server_default=text("0"))
