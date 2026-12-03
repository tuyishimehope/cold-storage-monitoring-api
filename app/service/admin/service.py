"""Admin actions: clients, rooms, sensors and batches."""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import AlertKind, Batch, Client, Role, Room, Sensor, UserAccount
from app.schemas.admin import (
    BatchEnd,
    BatchIn,
    ClientIn,
    ClientOut,
    RoomIn,
    SensorIn,
    SensorKey,
    SensorOut,
)
from app.service.alerts.service import resolve_alerts
from app.service.auth.service import hash_password, normalize_email
from app.service.errors import ConflictError, InvalidRequestError, NotFoundError
from app.service.sensors.keys import hash_api_key, new_api_key


async def _commit_or_conflict(session: AsyncSession, message: str) -> None:
    # The checks before each insert give clear errors; this catches the rare
    # case where two admins add the same thing at the same moment.
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise ConflictError(message) from e


async def create_client(session: AsyncSession, data: ClientIn) -> ClientOut:
    email = normalize_email(data.email)
    if await session.scalar(select(UserAccount.id).where(UserAccount.email == email)):
        raise ConflictError(f"A login with email {email} already exists")

    client = Client(name=data.name)
    session.add(client)
    await session.flush()  # assigns client.id
    session.add(
        UserAccount(
            email=email,
            password_hash=hash_password(data.password),
            role=Role.CLIENT,
            client_id=client.id,
        )
    )
    await _commit_or_conflict(session, f"A login with email {email} already exists")
    await session.refresh(client)
    return ClientOut(
        id=client.id, name=client.name, email=email, created_at=client.created_at
    )


async def create_room(session: AsyncSession, data: RoomIn) -> Room:
    if await session.get(Room, data.room_number):
        raise ConflictError(f"Room {data.room_number} already exists")
    room = Room(**data.model_dump())
    session.add(room)
    await _commit_or_conflict(session, f"Room {data.room_number} already exists")
    await session.refresh(room)
    return room


async def create_sensor(session: AsyncSession, data: SensorIn) -> SensorKey:
    """Register a sensor and issue its API key (returned once, never stored)."""
    if not await session.get(Room, data.room_number):
        raise NotFoundError(f"Room {data.room_number} not found")
    if await session.get(Sensor, data.sensor_id):
        raise ConflictError(f"Sensor {data.sensor_id} already exists")
    api_key = new_api_key()
    sensor = Sensor(**data.model_dump(), api_key_hash=hash_api_key(api_key))
    session.add(sensor)
    await _commit_or_conflict(session, f"Sensor {data.sensor_id} already exists")
    await session.refresh(sensor)
    return SensorKey(sensor=SensorOut.model_validate(sensor), api_key=api_key)


async def _get_sensor_for_update(session: AsyncSession, sensor_id: str) -> Sensor:
    sensor = await session.get(Sensor, sensor_id, with_for_update=True)
    if sensor is None:
        raise NotFoundError(f"Sensor {sensor_id} not found")
    return sensor


async def rotate_sensor_key(session: AsyncSession, sensor_id: str) -> SensorKey:
    """Issue a new key; the old one stops working at once (e.g. after a leak,
    or for sensors registered before keys existed)."""
    sensor = await _get_sensor_for_update(session, sensor_id)
    api_key = new_api_key()
    sensor.api_key_hash = hash_api_key(api_key)
    await session.commit()
    await session.refresh(sensor)
    return SensorKey(sensor=SensorOut.model_validate(sensor), api_key=api_key)


async def deactivate_sensor(
    session: AsyncSession, sensor_id: str, now: datetime
) -> Sensor:
    """Take a sensor out of service: its key stops working, it is no longer
    watched for silence, and its open alerts are resolved."""
    sensor = await _get_sensor_for_update(session, sensor_id)
    if sensor.deactivated_at is not None:
        raise ConflictError(f"Sensor {sensor_id} is already deactivated")
    sensor.deactivated_at = now
    await resolve_alerts(session, sensor_id, list(AlertKind), now)
    await session.commit()
    await session.refresh(sensor)
    return sensor


async def reactivate_sensor(
    session: AsyncSession, sensor_id: str, now: datetime
) -> Sensor:
    """Back in service: its key works again, and it has STALE_AFTER_MINUTES
    to send a reading before it counts as silent."""
    sensor = await _get_sensor_for_update(session, sensor_id)
    if sensor.deactivated_at is None:
        raise ConflictError(f"Sensor {sensor_id} is already active")
    sensor.deactivated_at = None
    sensor.active_since = now
    await session.commit()
    await session.refresh(sensor)
    return sensor


async def list_sensors(session: AsyncSession) -> list[Sensor]:
    result = await session.scalars(
        select(Sensor).order_by(Sensor.room_number, Sensor.sensor_id)
    )
    return list(result.all())


async def create_batch(session: AsyncSession, data: BatchIn) -> Batch:
    if not await session.get(Client, data.client_id):
        raise NotFoundError(f"Client {data.client_id} not found")
    if not await session.get(Room, data.room_number):
        raise NotFoundError(f"Room {data.room_number} not found")
    batch = Batch(**data.model_dump())
    session.add(batch)
    await session.commit()
    await session.refresh(batch)
    return batch


async def end_batch(session: AsyncSession, batch_id: int, data: BatchEnd) -> Batch:
    batch = await session.get(Batch, batch_id, with_for_update=True)
    if batch is None:
        raise NotFoundError(f"Batch {batch_id} not found")
    # A batch's span decides what the client may see; it is set once, not edited.
    if batch.end_at is not None:
        raise ConflictError(f"Batch {batch_id} already ended at {batch.end_at}")
    if data.end_at <= batch.start_at:
        raise InvalidRequestError("end_at must be after the batch's start_at")
    batch.end_at = data.end_at
    await session.commit()
    return batch
