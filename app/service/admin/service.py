"""Admin actions: clients, logins, rooms, sensors, batches and quiet windows.

Every change is written to the audit log in the same transaction.
"""

from datetime import datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import (
    AlertKind,
    Batch,
    Client,
    QuietWindow,
    Role,
    Room,
    RoomContact,
    RoomLimit,
    Sensor,
    UserAccount,
)
from app.schemas.admin import (
    BatchEnd,
    BatchIn,
    CalibrationIn,
    ClientIn,
    ClientOut,
    ContactIn,
    ContactOut,
    LimitIn,
    LimitOut,
    QuietWindowIn,
    RoomIn,
    RoomOut,
    RoomUpdate,
    SensorIn,
    SensorKey,
    SensorOut,
)
from app.service import audit
from app.service.alerts.service import resolve_alerts, room_contacts
from app.service.auth.service import hash_password, normalize_email
from app.service.errors import ConflictError, InvalidRequestError, NotFoundError
from app.service.rules import TEMPERATURE
from app.service.sensors.keys import hash_api_key, new_api_key


async def _commit_or_conflict(session: AsyncSession, message: str) -> None:
    # The checks before each insert give clear errors; this catches the rare
    # case where two admins add the same thing at the same moment.
    try:
        await session.commit()
    except IntegrityError as e:
        await session.rollback()
        raise ConflictError(message) from e


# --- Clients and logins ------------------------------------------------------


async def _email_is_free(session: AsyncSession, email: str) -> None:
    if await session.scalar(select(UserAccount.id).where(UserAccount.email == email)):
        raise ConflictError(f"A login with email {email} already exists")


async def create_client(
    session: AsyncSession, data: ClientIn, actor: UserAccount
) -> ClientOut:
    email = normalize_email(data.email)
    await _email_is_free(session, email)

    client = Client(name=data.name)
    session.add(client)
    await session.flush()  # assigns client.id
    user = UserAccount(
        email=email,
        password_hash=hash_password(data.password),
        role=Role.CLIENT,
        client_id=client.id,
        can_manage_users=True,  # the first login looks after the others
    )
    session.add(user)
    await session.flush()
    audit.record(
        session,
        actor=actor,
        action="client.create",
        target_type="client",
        target_id=client.id,
        details={"name": client.name, "first_login": email},
    )
    await _commit_or_conflict(session, f"A login with email {email} already exists")
    await session.refresh(client)
    return ClientOut(
        id=client.id, name=client.name, email=email, created_at=client.created_at
    )


async def add_client_user(
    session: AsyncSession,
    client_id: int,
    email: str,
    password: str,
    can_manage_users: bool,
    actor: UserAccount,
) -> UserAccount:
    email = normalize_email(email)
    await _email_is_free(session, email)
    user = UserAccount(
        email=email,
        password_hash=hash_password(password),
        role=Role.CLIENT,
        client_id=client_id,
        can_manage_users=can_manage_users,
    )
    session.add(user)
    await session.flush()
    audit.record(
        session,
        actor=actor,
        action="user.create",
        target_type="user",
        target_id=user.id,
        details={"email": email, "client_id": client_id},
    )
    await _commit_or_conflict(session, f"A login with email {email} already exists")
    await session.refresh(user)
    return user


async def list_client_users(session: AsyncSession, client_id: int) -> list[UserAccount]:
    result = await session.scalars(
        select(UserAccount)
        .where(UserAccount.client_id == client_id)
        .order_by(UserAccount.email)
    )
    return list(result.all())


async def set_user_active(
    session: AsyncSession,
    user_id: int,
    active: bool,
    actor: UserAccount,
    client_id: int | None = None,
) -> UserAccount:
    """Switch a login off (its tokens stop working at once) or back on.
    With client_id, only that client's logins can be changed."""
    user = await session.get(UserAccount, user_id, with_for_update=True)
    if user is None or (client_id is not None and user.client_id != client_id):
        raise NotFoundError(f"User {user_id} not found")
    if user.id == actor.id:
        raise InvalidRequestError("You can't switch off your own login")
    user.is_active = active
    audit.record(
        session,
        actor=actor,
        action="user.reactivate" if active else "user.deactivate",
        target_type="user",
        target_id=user.id,
    )
    await session.commit()
    await session.refresh(user)
    return user


# --- Rooms -------------------------------------------------------------------


async def _room_or_404(session: AsyncSession, room_number: int) -> Room:
    room = await session.get(Room, room_number)
    if room is None:
        raise NotFoundError(f"Room {room_number} not found")
    return room


async def room_out(session: AsyncSession, room: Room) -> RoomOut:
    limits = await session.scalars(
        select(RoomLimit)
        .where(RoomLimit.room_number == room.room_number)
        .order_by(RoomLimit.type_of_sensor)
    )
    return RoomOut(
        room_number=room.room_number,
        name=room.name,
        min_c=room.min_c,
        max_c=room.max_c,
        alert_delay_minutes=room.alert_delay_minutes,
        created_at=room.created_at,
        contacts=[
            ContactOut.model_validate(c)
            for c in await room_contacts(session, room.room_number)
        ],
        limits=[
            LimitOut(
                type_of_sensor=TEMPERATURE, min_value=room.min_c, max_value=room.max_c
            )
        ]
        + [
            LimitOut(
                type_of_sensor=limit.type_of_sensor,
                min_value=limit.min_value,
                max_value=limit.max_value,
            )
            for limit in limits.all()
        ],
    )


def _add_contacts(
    session: AsyncSession, room_number: int, contacts: list[ContactIn]
) -> None:
    for position, contact in enumerate(contacts, start=1):
        session.add(
            RoomContact(
                room_number=room_number,
                position=position,
                name=contact.name,
                address=contact.address,
                days=sorted(contact.days),
                on_duty_from=contact.on_duty_from,
                on_duty_to=contact.on_duty_to,
            )
        )


async def create_room(
    session: AsyncSession, data: RoomIn, actor: UserAccount
) -> RoomOut:
    if await session.get(Room, data.room_number):
        raise ConflictError(f"Room {data.room_number} already exists")
    room = Room(**data.model_dump(exclude={"contacts"}))
    session.add(room)
    await session.flush()
    _add_contacts(session, room.room_number, data.contacts)
    audit.record(
        session,
        actor=actor,
        action="room.create",
        target_type="room",
        target_id=room.room_number,
        details=data.model_dump(mode="json"),
    )
    await _commit_or_conflict(session, f"Room {data.room_number} already exists")
    await session.refresh(room)
    return await room_out(session, room)


async def get_room(session: AsyncSession, room_number: int) -> RoomOut:
    return await room_out(session, await _room_or_404(session, room_number))


async def update_room(
    session: AsyncSession, room_number: int, data: RoomUpdate, actor: UserAccount
) -> RoomOut:
    room = await _room_or_404(session, room_number)
    changes = data.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(room, field, value)
    audit.record(
        session,
        actor=actor,
        action="room.update",
        target_type="room",
        target_id=room_number,
        details=changes,
    )
    await session.commit()
    return await room_out(session, room)


async def replace_contacts(
    session: AsyncSession,
    room_number: int,
    contacts: list[ContactIn],
    actor: UserAccount,
    now: datetime,
) -> RoomOut:
    """The new list takes over at once. Old contacts are kept (marked
    removed) because past notifications point at them."""
    room = await _room_or_404(session, room_number)
    await session.execute(
        update(RoomContact)
        .where(RoomContact.room_number == room_number, RoomContact.removed_at.is_(None))
        .values(removed_at=now)
    )
    _add_contacts(session, room_number, contacts)
    audit.record(
        session,
        actor=actor,
        action="room.contacts",
        target_type="room",
        target_id=room_number,
        details={"contacts": [c.model_dump(mode="json") for c in contacts]},
    )
    await session.commit()
    return await room_out(session, room)


async def set_limit(
    session: AsyncSession,
    room_number: int,
    type_of_sensor: str,
    data: LimitIn,
    actor: UserAccount,
) -> RoomOut:
    room = await _room_or_404(session, room_number)
    if type_of_sensor == TEMPERATURE:
        if data.min_value is None or data.max_value is None:
            raise InvalidRequestError("temperature needs both min_value and max_value")
        room.min_c, room.max_c = data.min_value, data.max_value
    else:
        limit = await session.get(RoomLimit, (room_number, type_of_sensor))
        if limit is None:
            session.add(
                RoomLimit(
                    room_number=room_number,
                    type_of_sensor=type_of_sensor,
                    min_value=data.min_value,
                    max_value=data.max_value,
                )
            )
        else:
            limit.min_value, limit.max_value = data.min_value, data.max_value
    audit.record(
        session,
        actor=actor,
        action="room.limit",
        target_type="room",
        target_id=room_number,
        details={"type_of_sensor": type_of_sensor, **data.model_dump()},
    )
    await session.commit()
    return await room_out(session, room)


async def remove_limit(
    session: AsyncSession, room_number: int, type_of_sensor: str, actor: UserAccount
) -> RoomOut:
    room = await _room_or_404(session, room_number)
    if type_of_sensor == TEMPERATURE:
        raise InvalidRequestError("a room always has a temperature range")
    limit = await session.get(RoomLimit, (room_number, type_of_sensor))
    if limit is None:
        raise NotFoundError(f"No {type_of_sensor} limit in room {room_number}")
    await session.delete(limit)
    audit.record(
        session,
        actor=actor,
        action="room.limit_remove",
        target_type="room",
        target_id=room_number,
        details={"type_of_sensor": type_of_sensor},
    )
    await session.commit()
    return await room_out(session, room)


# --- Sensors -----------------------------------------------------------------


async def create_sensor(
    session: AsyncSession, data: SensorIn, actor: UserAccount
) -> SensorKey:
    """Register a sensor and issue its API key (returned once, never stored)."""
    await _room_or_404(session, data.room_number)
    if await session.get(Sensor, data.sensor_id):
        raise ConflictError(f"Sensor {data.sensor_id} already exists")
    api_key = new_api_key()
    sensor = Sensor(**data.model_dump(), api_key_hash=hash_api_key(api_key))
    session.add(sensor)
    audit.record(
        session,
        actor=actor,
        action="sensor.create",
        target_type="sensor",
        target_id=data.sensor_id,
        details=data.model_dump(),
    )
    await _commit_or_conflict(session, f"Sensor {data.sensor_id} already exists")
    await session.refresh(sensor)
    return SensorKey(sensor=SensorOut.model_validate(sensor), api_key=api_key)


async def _get_sensor_for_update(session: AsyncSession, sensor_id: str) -> Sensor:
    sensor = await session.get(Sensor, sensor_id, with_for_update=True)
    if sensor is None:
        raise NotFoundError(f"Sensor {sensor_id} not found")
    return sensor


async def rotate_sensor_key(
    session: AsyncSession, sensor_id: str, actor: UserAccount
) -> SensorKey:
    """Issue a new key; the old one stops working at once (e.g. after a leak,
    or for sensors registered before keys existed)."""
    sensor = await _get_sensor_for_update(session, sensor_id)
    api_key = new_api_key()
    sensor.api_key_hash = hash_api_key(api_key)
    audit.record(
        session,
        actor=actor,
        action="sensor.rotate_key",
        target_type="sensor",
        target_id=sensor_id,
    )
    await session.commit()
    await session.refresh(sensor)
    return SensorKey(sensor=SensorOut.model_validate(sensor), api_key=api_key)


async def deactivate_sensor(
    session: AsyncSession, sensor_id: str, actor: UserAccount, now: datetime
) -> Sensor:
    """Take a sensor out of service: its key stops working, it is no longer
    watched for silence, and its open alerts are resolved."""
    sensor = await _get_sensor_for_update(session, sensor_id)
    if sensor.deactivated_at is not None:
        raise ConflictError(f"Sensor {sensor_id} is already deactivated")
    sensor.deactivated_at = now
    await resolve_alerts(session, sensor_id, list(AlertKind), now)
    audit.record(
        session,
        actor=actor,
        action="sensor.deactivate",
        target_type="sensor",
        target_id=sensor_id,
        at=now,
    )
    await session.commit()
    await session.refresh(sensor)
    return sensor


async def reactivate_sensor(
    session: AsyncSession, sensor_id: str, actor: UserAccount, now: datetime
) -> Sensor:
    """Back in service: its key works again, and it has STALE_AFTER_MINUTES
    to send a reading before it counts as silent."""
    sensor = await _get_sensor_for_update(session, sensor_id)
    if sensor.deactivated_at is None:
        raise ConflictError(f"Sensor {sensor_id} is already active")
    sensor.deactivated_at = None
    sensor.active_since = now
    audit.record(
        session,
        actor=actor,
        action="sensor.reactivate",
        target_type="sensor",
        target_id=sensor_id,
        at=now,
    )
    await session.commit()
    await session.refresh(sensor)
    return sensor


async def calibrate_sensor(
    session: AsyncSession, sensor_id: str, data: CalibrationIn, actor: UserAccount
) -> Sensor:
    sensor = await _get_sensor_for_update(session, sensor_id)
    previous = sensor.calibration_offset_c
    sensor.calibration_offset_c = data.offset_c
    sensor.calibrated_at = data.calibrated_at
    sensor.calibration_due_at = data.due_at
    audit.record(
        session,
        actor=actor,
        action="sensor.calibrate",
        target_type="sensor",
        target_id=sensor_id,
        details={"previous_offset_c": previous, **data.model_dump(mode="json")},
    )
    await session.commit()
    await session.refresh(sensor)
    return sensor


async def list_sensors(session: AsyncSession) -> list[Sensor]:
    result = await session.scalars(
        select(Sensor).order_by(Sensor.room_number, Sensor.sensor_id)
    )
    return list(result.all())


# --- Batches -----------------------------------------------------------------


async def create_batch(
    session: AsyncSession, data: BatchIn, actor: UserAccount
) -> Batch:
    if not await session.get(Client, data.client_id):
        raise NotFoundError(f"Client {data.client_id} not found")
    await _room_or_404(session, data.room_number)
    batch = Batch(**data.model_dump())
    session.add(batch)
    await session.flush()
    audit.record(
        session,
        actor=actor,
        action="batch.create",
        target_type="batch",
        target_id=batch.id,
        details=data.model_dump(mode="json"),
    )
    await session.commit()
    await session.refresh(batch)
    return batch


async def end_batch(
    session: AsyncSession, batch_id: int, data: BatchEnd, actor: UserAccount
) -> Batch:
    batch = await session.get(Batch, batch_id, with_for_update=True)
    if batch is None:
        raise NotFoundError(f"Batch {batch_id} not found")
    # A batch's span decides what the client may see; it is set once, not edited.
    if batch.end_at is not None:
        raise ConflictError(f"Batch {batch_id} already ended at {batch.end_at}")
    if data.end_at <= batch.start_at:
        raise InvalidRequestError("end_at must be after the batch's start_at")
    batch.end_at = data.end_at
    audit.record(
        session,
        actor=actor,
        action="batch.end",
        target_type="batch",
        target_id=batch_id,
        details=data.model_dump(mode="json"),
    )
    await session.commit()
    return batch


# --- Quiet windows -------------------------------------------------------------


async def create_quiet_window(
    session: AsyncSession, data: QuietWindowIn, actor: UserAccount
) -> QuietWindow:
    await _room_or_404(session, data.room_number)
    if data.sensor_id is not None:
        sensor = await session.get(Sensor, data.sensor_id)
        if sensor is None or sensor.room_number != data.room_number:
            raise NotFoundError(
                f"Sensor {data.sensor_id} not found in room {data.room_number}"
            )
    window = QuietWindow(**data.model_dump(), created_by=actor.id)
    session.add(window)
    await session.flush()
    audit.record(
        session,
        actor=actor,
        action="quiet_window.create",
        target_type="quiet_window",
        target_id=window.id,
        details=data.model_dump(mode="json"),
    )
    await session.commit()
    await session.refresh(window)
    return window


async def list_quiet_windows(
    session: AsyncSession, room_number: int | None
) -> list[QuietWindow]:
    stmt = (
        select(QuietWindow)
        .where(QuietWindow.removed_at.is_(None))
        .order_by(QuietWindow.room_number, QuietWindow.start_at)
    )
    if room_number is not None:
        stmt = stmt.where(QuietWindow.room_number == room_number)
    return list((await session.scalars(stmt)).all())


async def remove_quiet_window(
    session: AsyncSession, window_id: int, actor: UserAccount, now: datetime
) -> None:
    window = await session.get(QuietWindow, window_id, with_for_update=True)
    if window is None or window.removed_at is not None:
        raise NotFoundError(f"Quiet window {window_id} not found")
    window.removed_at = now
    audit.record(
        session,
        actor=actor,
        action="quiet_window.remove",
        target_type="quiet_window",
        target_id=window_id,
        at=now,
    )
    await session.commit()
