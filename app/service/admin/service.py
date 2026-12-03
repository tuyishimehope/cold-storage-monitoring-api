"""Admin actions: clients, rooms, sensors and batches."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Batch, Client, Role, Room, Sensor, UserAccount
from app.schemas.admin import (
    BatchEnd,
    BatchIn,
    ClientIn,
    ClientOut,
    RoomIn,
    SensorIn,
)
from app.service.auth.service import hash_password, normalize_email
from app.service.errors import ConflictError, InvalidRequestError, NotFoundError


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


async def create_sensor(session: AsyncSession, data: SensorIn) -> Sensor:
    if not await session.get(Room, data.room_number):
        raise NotFoundError(f"Room {data.room_number} not found")
    if await session.get(Sensor, data.sensor_id):
        raise ConflictError(f"Sensor {data.sensor_id} already exists")
    sensor = Sensor(**data.model_dump())
    session.add(sensor)
    await _commit_or_conflict(session, f"Sensor {data.sensor_id} already exists")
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
