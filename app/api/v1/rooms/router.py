from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Path, status

from app.db.dependency import SessionDep
from app.schemas.rooms import RoomCurrent
from app.service.rooms.service import get_current_room

ROOMS_ROUTER = APIRouter(prefix="/api/v1/rooms", tags=["rooms"])


@ROOMS_ROUTER.get("/{room_number}/current")
async def read_current_room(
    room_number: Annotated[int, Path(ge=1)], session: SessionDep
) -> RoomCurrent:
    room = await get_current_room(session, room_number, now=datetime.now(UTC))
    if room is None:
        # Without a rooms table (R9) we can't tell "unknown room" from
        # "room with no sensor data yet"; both are 404 for now.
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, f"No readings for room {room_number}"
        )
    return room
