from datetime import datetime

from pydantic import BaseModel

from app.schemas.readings import ReadingOut


class HistoryPage(BaseModel):
    """Readings of one room in [start, end), oldest first, by server clock.

    When next_after_id is set there are more readings: ask again with
    after_id=next_after_id to get the next page.
    """

    room_number: int
    start: datetime | None
    end: datetime | None
    readings: list[ReadingOut]
    next_after_id: int | None
