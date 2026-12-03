"""Query parameters shared by the history endpoints."""

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Query
from pydantic import AwareDatetime

from app.config.settings import settings
from app.service.history.service import check_period


@dataclass(frozen=True)
class Period:
    start: AwareDatetime | None
    end: AwareDatetime | None
    limit: int
    after_id: int | None


def period_params(
    start: Annotated[
        AwareDatetime | None, Query(description="Inclusive, with timezone")
    ] = None,
    end: Annotated[
        AwareDatetime | None, Query(description="Exclusive, with timezone")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=settings.HISTORY_PAGE_MAX)] = 1000,
    after_id: Annotated[
        int | None, Query(description="next_after_id from the previous page")
    ] = None,
) -> Period:
    check_period(start, end)
    return Period(start=start, end=end, limit=limit, after_id=after_id)


PeriodDep = Annotated[Period, Depends(period_params)]
