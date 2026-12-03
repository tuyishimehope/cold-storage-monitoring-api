from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, status

from app.api.v1.auth.dependency import require_admin
from app.api.v1.history_params import PeriodDep
from app.db.dependency import SessionDep
from app.schemas.history import HistoryPage
from app.schemas.rooms import RoomCurrent
from app.service.history.service import room_history
from app.service.rooms.service import get_current_room

ROOMS_ROUTER = APIRouter(prefix="/api/v1/rooms", tags=["rooms"])

RoomNumber = Annotated[int, Path(ge=1)]


@ROOMS_ROUTER.get("/{room_number}/current")
async def read_current_room(
    room_number: RoomNumber, session: SessionDep
) -> RoomCurrent:
    room = await get_current_room(session, room_number, now=datetime.now(UTC))
    if room is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"No readings for room {room_number}"
        )
    return room


@ROOMS_ROUTER.get("/{room_number}/readings", dependencies=[Depends(require_admin)])
async def read_room_history(
    room_number: RoomNumber, period: PeriodDep, session: SessionDep
) -> HistoryPage:
    """All readings of a room for a chosen period (admins only)."""
    return await room_history(
        session,
        room_number,
        period.start,
        period.end,
        period.limit,
        period.after_id,
    )
