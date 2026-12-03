# Import every model here, so Base.metadata knows all tables
# (Alembic's autogenerate reads Base.metadata).
from app.models.model import (
    Alert,
    AlertKind,
    AlertNotification,
    Batch,
    Client,
    ContactRole,
    Role,
    Room,
    Sensor,
    SensorReading,
    UserAccount,
)

__all__ = [
    "Alert",
    "AlertKind",
    "AlertNotification",
    "Batch",
    "Client",
    "ContactRole",
    "Role",
    "Room",
    "Sensor",
    "SensorReading",
    "UserAccount",
]
