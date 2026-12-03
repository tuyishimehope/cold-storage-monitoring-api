from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status
from fastapi.responses import StreamingResponse

from app.api.v1.auth.dependency import require_admin
from app.api.v1.history_params import (
    BucketQuery,
    PeriodDep,
    PeriodOnlyDep,
    csv_response,
)
from app.db.dependency import SessionDep
from app.schemas.history import Bucket, HistoryPage, HistorySummary
from app.schemas.rooms import RoomCurrent, RoomOverview
from app.service.history.service import room_csv, room_history, room_summary
from app.service.rooms.service import get_current_room, rooms_overview

ROOMS_ROUTER = APIRouter(prefix="/api/v1/rooms", tags=["rooms"])

RoomNumber = Annotated[int, Path(ge=1)]


@ROOMS_ROUTER.get("", dependencies=[Depends(require_admin)])
async def read_overview(session: SessionDep) -> list[RoomOverview]:
    """Every room's status, sensors and open alerts (admins only)."""
    return await rooms_overview(session, datetime.now(UTC))


@ROOMS_ROUTER.get("/{room_number}/current")
async def read_current_room(
    room_number: RoomNumber, session: SessionDep
) -> RoomCurrent:
    room = await get_current_room(session, room_number, now=datetime.now(UTC))
    if room is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Room {room_number} not found")
    return room


@ROOMS_ROUTER.get("/{room_number}/readings", dependencies=[Depends(require_admin)])
async def read_room_history(
    room_number: RoomNumber, period: PeriodDep, session: SessionDep
) -> HistoryPage:
    """All readings of a room for a chosen period (admins only)."""
    return await room_history(
        session, room_number, period.start, period.end, period.limit, period.after_id
    )


@ROOMS_ROUTER.get(
    "/{room_number}/readings/summary", dependencies=[Depends(require_admin)]
)
async def read_room_summary(
    room_number: RoomNumber,
    period: PeriodOnlyDep,
    session: SessionDep,
    bucket: BucketQuery = Bucket.HOUR,
) -> HistorySummary:
    """Min, max and average per hour or day and sensor type (admins only)."""
    return await room_summary(session, room_number, period.start, period.end, bucket)


@ROOMS_ROUTER.get(
    "/{room_number}/readings.csv",
    dependencies=[Depends(require_admin)],
    response_class=StreamingResponse,
)
async def export_room_history(
    room_number: RoomNumber, period: PeriodOnlyDep, session: SessionDep
) -> StreamingResponse:
    """Every reading of the room in the period, as CSV (admins only)."""
    return csv_response(
        room_csv(session, room_number, period.start, period.end),
        f"room-{room_number}-readings.csv",
    )
