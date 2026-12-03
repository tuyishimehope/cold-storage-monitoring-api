from datetime import UTC, datetime

from fastapi import APIRouter, Depends, status

from app.api.v1.auth.dependency import require_admin
from app.db.dependency import SessionDep
from app.models.model import Batch, Room, Sensor
from app.schemas.admin import (
    BatchEnd,
    BatchIn,
    BatchOut,
    ClientIn,
    ClientOut,
    RoomIn,
    RoomOut,
    SensorIn,
    SensorKey,
    SensorOut,
)
from app.service.admin import service

ADMIN_ROUTER = APIRouter(
    prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)]
)


@ADMIN_ROUTER.post("/clients", status_code=status.HTTP_201_CREATED)
async def add_client(data: ClientIn, session: SessionDep) -> ClientOut:
    return await service.create_client(session, data)


@ADMIN_ROUTER.post(
    "/rooms", status_code=status.HTTP_201_CREATED, response_model=RoomOut
)
async def add_room(data: RoomIn, session: SessionDep) -> Room:
    return await service.create_room(session, data)


@ADMIN_ROUTER.post("/sensors", status_code=status.HTTP_201_CREATED)
async def add_sensor(data: SensorIn, session: SessionDep) -> SensorKey:
    """Register a sensor. The response holds its API key, shown only once."""
    return await service.create_sensor(session, data)


@ADMIN_ROUTER.post("/sensors/{sensor_id}/rotate-key")
async def rotate_sensor_key(sensor_id: str, session: SessionDep) -> SensorKey:
    """Issue a new API key; the old one stops working. Shown only once."""
    return await service.rotate_sensor_key(session, sensor_id)


@ADMIN_ROUTER.post("/sensors/{sensor_id}/deactivate", response_model=SensorOut)
async def deactivate_sensor(sensor_id: str, session: SessionDep) -> Sensor:
    """Out of service: readings are refused, no silence alerts, open alerts
    are resolved."""
    return await service.deactivate_sensor(session, sensor_id, datetime.now(UTC))


@ADMIN_ROUTER.post("/sensors/{sensor_id}/reactivate", response_model=SensorOut)
async def reactivate_sensor(sensor_id: str, session: SessionDep) -> Sensor:
    return await service.reactivate_sensor(session, sensor_id, datetime.now(UTC))


@ADMIN_ROUTER.get("/sensors", response_model=list[SensorOut])
async def list_sensors(session: SessionDep) -> list[Sensor]:
    """Every registered sensor (active or not) with its type, room and position."""
    return await service.list_sensors(session)


@ADMIN_ROUTER.post(
    "/batches", status_code=status.HTTP_201_CREATED, response_model=BatchOut
)
async def add_batch(data: BatchIn, session: SessionDep) -> Batch:
    return await service.create_batch(session, data)


@ADMIN_ROUTER.post("/batches/{batch_id}/end", response_model=BatchOut)
async def end_batch(batch_id: int, data: BatchEnd, session: SessionDep) -> Batch:
    """Record when the batch left the room. Its span can't change afterwards."""
    return await service.end_batch(session, batch_id, data)
