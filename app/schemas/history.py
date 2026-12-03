from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel

from app.schemas.readings import ReadingOut


class HistoryPage(BaseModel):
    """Readings of one room in [start, end), oldest first, by server clock.

    When next_after_id is set there are more readings: ask again with
    after_id=next_after_id to get the next page. archived_months lists months
    in the period whose readings were moved to an archive file.
    """

    room_number: int
    start: datetime | None
    end: datetime | None
    readings: list[ReadingOut]
    next_after_id: int | None
    archived_months: list[date] = []


class Bucket(StrEnum):
    HOUR = "hour"
    DAY = "day"


class SummaryRow(BaseModel):
    """One hour or day of one sensor type in the room."""

    bucket_start: datetime
    type_of_sensor: str
    readings: int
    min: float
    max: float
    average: float


class HistorySummary(BaseModel):
    room_number: int
    start: datetime | None
    end: datetime | None
    bucket: Bucket
    rows: list[SummaryRow]
    archived_months: list[date] = []
