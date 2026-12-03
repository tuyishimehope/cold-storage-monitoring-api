from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.api.v1.auth.dependency import AdminUser, require_admin
from app.db.dependency import SessionDep
from app.models.model import (
    AuditEvent,
    Batch,
    QuietWindow,
    ReadingArchive,
    Sensor,
    UserAccount,
)
from app.schemas.admin import (
    ArchiveOut,
    AuditEventOut,
    BatchEnd,
    BatchIn,
    BatchOut,
    CalibrationIn,
    ClientIn,
    ClientOut,
    ContactList,
    LimitIn,
    QuietWindowIn,
    QuietWindowOut,
    RoomIn,
    RoomOut,
    RoomUpdate,
    SensorHealth,
    SensorIn,
    SensorKey,
    SensorOut,
    UserOut,
)
from app.schemas.reports import BatchReport
from app.service import audit
from app.service.admin import service
from app.service.reports.service import batch_report
from app.service.retention.service import list_archives
from app.service.sensors.health import sensor_health

ADMIN_ROUTER = APIRouter(
    prefix="/api/v1/admin", tags=["admin"], dependencies=[Depends(require_admin)]
)


def _now() -> datetime:
    return datetime.now(UTC)


# --- Clients and logins ------------------------------------------------------


@ADMIN_ROUTER.post("/clients", status_code=status.HTTP_201_CREATED)
async def add_client(
    data: ClientIn, actor: AdminUser, session: SessionDep
) -> ClientOut:
    """A new client and its first login, who may then add colleagues."""
    return await service.create_client(session, data, actor)


@ADMIN_ROUTER.post("/users/{user_id}/deactivate", response_model=UserOut)
async def deactivate_user(
    user_id: int, actor: AdminUser, session: SessionDep
) -> UserAccount:
    """Switch a login off; its tokens stop working at once."""
    return await service.set_user_active(session, user_id, False, actor)


@ADMIN_ROUTER.post("/users/{user_id}/reactivate", response_model=UserOut)
async def reactivate_user(
    user_id: int, actor: AdminUser, session: SessionDep
) -> UserAccount:
    return await service.set_user_active(session, user_id, True, actor)


# --- Rooms -------------------------------------------------------------------


@ADMIN_ROUTER.post("/rooms", status_code=status.HTTP_201_CREATED)
async def add_room(data: RoomIn, actor: AdminUser, session: SessionDep) -> RoomOut:
    return await service.create_room(session, data, actor)


@ADMIN_ROUTER.get("/rooms/{room_number}")
async def read_room(room_number: int, session: SessionDep) -> RoomOut:
    return await service.get_room(session, room_number)


@ADMIN_ROUTER.patch("/rooms/{room_number}")
async def update_room(
    room_number: int, data: RoomUpdate, actor: AdminUser, session: SessionDep
) -> RoomOut:
    return await service.update_room(session, room_number, data, actor)


@ADMIN_ROUTER.put("/rooms/{room_number}/contacts")
async def replace_contacts(
    room_number: int, contacts: ContactList, actor: AdminUser, session: SessionDep
) -> RoomOut:
    """Replace who is told about the room's alerts, in escalation order."""
    return await service.replace_contacts(session, room_number, contacts, actor, _now())


@ADMIN_ROUTER.put("/rooms/{room_number}/limits/{type_of_sensor}")
async def set_limit(
    room_number: int,
    type_of_sensor: str,
    data: LimitIn,
    actor: AdminUser,
    session: SessionDep,
) -> RoomOut:
    """Safe range for one sensor type in the room (temperature included)."""
    return await service.set_limit(session, room_number, type_of_sensor, data, actor)


@ADMIN_ROUTER.delete("/rooms/{room_number}/limits/{type_of_sensor}")
async def remove_limit(
    room_number: int, type_of_sensor: str, actor: AdminUser, session: SessionDep
) -> RoomOut:
    return await service.remove_limit(session, room_number, type_of_sensor, actor)


# --- Sensors -----------------------------------------------------------------


@ADMIN_ROUTER.post("/sensors", status_code=status.HTTP_201_CREATED)
async def add_sensor(
    data: SensorIn, actor: AdminUser, session: SessionDep
) -> SensorKey:
    """Register a sensor. The response holds its API key, shown only once."""
    return await service.create_sensor(session, data, actor)


@ADMIN_ROUTER.get("/sensors", response_model=list[SensorOut])
async def list_sensors(session: SessionDep) -> list[Sensor]:
    """Every registered sensor (active or not) with its type, room and position."""
    return await service.list_sensors(session)


@ADMIN_ROUTER.get("/sensors/health")
async def read_sensor_health(session: SessionDep) -> list[SensorHealth]:
    """Active sensors: last report, battery, signal, calibration, and flags."""
    return await sensor_health(session, _now())


@ADMIN_ROUTER.post("/sensors/{sensor_id}/rotate-key")
async def rotate_sensor_key(
    sensor_id: str, actor: AdminUser, session: SessionDep
) -> SensorKey:
    """Issue a new API key; the old one stops working. Shown only once."""
    return await service.rotate_sensor_key(session, sensor_id, actor)


@ADMIN_ROUTER.post("/sensors/{sensor_id}/deactivate", response_model=SensorOut)
async def deactivate_sensor(
    sensor_id: str, actor: AdminUser, session: SessionDep
) -> Sensor:
    """Out of service: readings are refused, no silence alerts, open alerts
    are resolved."""
    return await service.deactivate_sensor(session, sensor_id, actor, _now())


@ADMIN_ROUTER.post("/sensors/{sensor_id}/reactivate", response_model=SensorOut)
async def reactivate_sensor(
    sensor_id: str, actor: AdminUser, session: SessionDep
) -> Sensor:
    return await service.reactivate_sensor(session, sensor_id, actor, _now())


@ADMIN_ROUTER.post("/sensors/{sensor_id}/calibration", response_model=SensorOut)
async def calibrate_sensor(
    sensor_id: str, data: CalibrationIn, actor: AdminUser, session: SessionDep
) -> Sensor:
    """Record a calibration: its offset applies to readings from now on."""
    return await service.calibrate_sensor(session, sensor_id, data, actor)


# --- Batches -----------------------------------------------------------------


@ADMIN_ROUTER.post(
    "/batches", status_code=status.HTTP_201_CREATED, response_model=BatchOut
)
async def add_batch(data: BatchIn, actor: AdminUser, session: SessionDep) -> Batch:
    return await service.create_batch(session, data, actor)


@ADMIN_ROUTER.post("/batches/{batch_id}/end", response_model=BatchOut)
async def end_batch(
    batch_id: int, data: BatchEnd, actor: AdminUser, session: SessionDep
) -> Batch:
    """Record when the batch left the room. Its span can't change afterwards."""
    return await service.end_batch(session, batch_id, data, actor)


@ADMIN_ROUTER.get("/batches/{batch_id}/report")
async def read_batch_report(batch_id: int, session: SessionDep) -> BatchReport:
    return await batch_report(session, batch_id, None, _now())


# --- Quiet windows -------------------------------------------------------------


@ADMIN_ROUTER.post(
    "/quiet-windows", status_code=status.HTTP_201_CREATED, response_model=QuietWindowOut
)
async def add_quiet_window(
    data: QuietWindowIn, actor: AdminUser, session: SessionDep
) -> QuietWindow:
    """Nobody is told about the room's (or sensor's) alerts during the window;
    alerts still open when it ends are sent then."""
    return await service.create_quiet_window(session, data, actor)


@ADMIN_ROUTER.get("/quiet-windows", response_model=list[QuietWindowOut])
async def list_quiet_windows(
    session: SessionDep, room_number: int | None = None
) -> list[QuietWindow]:
    return await service.list_quiet_windows(session, room_number)


@ADMIN_ROUTER.delete(
    "/quiet-windows/{window_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def remove_quiet_window(
    window_id: int, actor: AdminUser, session: SessionDep
) -> None:
    await service.remove_quiet_window(session, window_id, actor, _now())


# --- Audit -----------------------------------------------------------------------


@ADMIN_ROUTER.get("/audit", response_model=list[AuditEventOut])
async def read_audit(
    session: SessionDep,
    target_type: str | None = None,
    target_id: str | None = None,
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> list[AuditEvent]:
    """Who changed what, newest first."""
    return await audit.list_events(session, target_type, target_id, limit)


@ADMIN_ROUTER.get("/archives", response_model=list[ArchiveOut])
async def read_archives(session: SessionDep) -> list[ReadingArchive]:
    """Months moved out of the live table (python -m app.cli archive-month)."""
    return await list_archives(session)
