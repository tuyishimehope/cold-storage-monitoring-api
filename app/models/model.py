from datetime import datetime
from enum import StrEnum

from sqlalchemy import DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class SensorReading(Base):
    """One stored sensor message. Rows are never edited or deleted (proof rule).

    Only an active, registered sensor can send (its API key is checked), but
    room_number and sensor_id are kept as sent, without foreign keys, so the
    record stays as received even if the sensor is later removed.
    """

    __tablename__ = "sensor_reading"

    id: Mapped[int] = mapped_column(primary_key=True)
    sensor_id: Mapped[str]
    type_of_sensor: Mapped[str]
    room_number: Mapped[int]
    sensor_position: Mapped[str]
    sensor_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    temperature: Mapped[float]
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        Index("ix_sensor_reading_sensor_id_received_at", "sensor_id", "received_at"),
        Index(
            "ix_sensor_reading_room_number_sensor_time", "room_number", "sensor_time"
        ),
        # History for a period is by server clock (received_at).
        Index(
            "ix_sensor_reading_room_number_received_at", "room_number", "received_at"
        ),
    )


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
    """A login. A client user belongs to exactly one client; an admin to none."""

    __tablename__ = "user_account"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String, unique=True)
    password_hash: Mapped[str]
    role: Mapped[Role] = mapped_column(String)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("client.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Room(Base):
    """A cold room, with its safe range and who to call when something is wrong."""

    __tablename__ = "room"

    room_number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str]
    min_c: Mapped[float]
    max_c: Mapped[float]
    primary_contact: Mapped[str]
    backup_contact: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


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
    # The temperature that opened an out_of_range alert.
    temperature: Mapped[float | None]
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    primary_notified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    backup_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    acknowledged_by: Mapped[int | None] = mapped_column(ForeignKey("user_account.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "uq_alert_open_per_sensor_kind",
            "sensor_id",
            "kind",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
    )


class ContactRole(StrEnum):
    PRIMARY = "primary"
    BACKUP = "backup"


class AlertNotification(Base):
    """Proof of who was told about an alert, and when."""

    __tablename__ = "alert_notification"

    id: Mapped[int] = mapped_column(primary_key=True)
    alert_id: Mapped[int] = mapped_column(ForeignKey("alert.id"), index=True)
    contact_role: Mapped[ContactRole] = mapped_column(String)
    contact: Mapped[str]
    message: Mapped[str]
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
