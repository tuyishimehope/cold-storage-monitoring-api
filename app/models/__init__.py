# Import every model here, so Base.metadata knows all tables
# (Alembic's autogenerate reads Base.metadata).
from app.models.model import SensorReading

__all__ = ["SensorReading"]
