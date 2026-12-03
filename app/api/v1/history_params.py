"""Query parameters and responses shared by the history endpoints."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime

from app.config.settings import settings
from app.schemas.history import Bucket
from app.service.history.service import check_period


@dataclass(frozen=True)
class Period:
    start: AwareDatetime | None
    end: AwareDatetime | None


def period_only(
    start: Annotated[
        AwareDatetime | None, Query(description="Inclusive, with timezone")
    ] = None,
    end: Annotated[
        AwareDatetime | None, Query(description="Exclusive, with timezone")
    ] = None,
) -> Period:
    check_period(start, end)
    return Period(start=start, end=end)


@dataclass(frozen=True)
class Page(Period):
    limit: int
    after_id: int | None


def period_params(
    period: Annotated[Period, Depends(period_only)],
    limit: Annotated[int, Query(ge=1, le=settings.HISTORY_PAGE_MAX)] = 1000,
    after_id: Annotated[
        int | None, Query(description="next_after_id from the previous page")
    ] = None,
) -> Page:
    return Page(start=period.start, end=period.end, limit=limit, after_id=after_id)


PeriodDep = Annotated[Page, Depends(period_params)]
PeriodOnlyDep = Annotated[Period, Depends(period_only)]
BucketQuery = Annotated[Bucket, Query(description="hour or day (UTC)")]


def csv_response(lines: AsyncIterator[str], filename: str) -> StreamingResponse:
    return StreamingResponse(
        lines,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
