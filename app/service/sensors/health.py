"""Sensor health: is each active sensor reporting, charged and calibrated?"""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.config.settings import settings
from app.schemas.admin import SensorHealth
from app.service.rules import is_stale
from app.service.sensors.state import sensor_states


async def sensor_health(session: AsyncSession, now: datetime) -> list[SensorHealth]:
    result = []
    for state in await sensor_states(session):
        latest = state.latest
        battery = latest.battery_pct if latest else None
        due = state.sensor.calibration_due_at
        result.append(
            SensorHealth(
                sensor_id=state.sensor.sensor_id,
                room_number=state.room.room_number,
                type_of_sensor=state.sensor.type_of_sensor,
                last_seen=latest.received_at if latest else None,
                battery_pct=battery,
                signal_dbm=latest.signal_dbm if latest else None,
                calibration_offset_c=state.sensor.calibration_offset_c,
                calibration_due_at=due,
                silent=is_stale(state.last_seen, now, state.rules),
                battery_low=battery is not None and battery < settings.BATTERY_LOW_PCT,
                calibration_overdue=due is not None and due <= now,
            )
        )
    return result
