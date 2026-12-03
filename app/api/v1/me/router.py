"""What a logged-in client may see and do: only their own batches, the
history and alerts of those batches, and their colleagues' logins."""

from datetime import UTC, datetime

from fastapi import APIRouter, status
from fastapi.responses import HTMLResponse, StreamingResponse

from app.api.v1.auth.dependency import ClientManager, ClientUser
from app.api.v1.history_params import (
    BucketQuery,
    PeriodDep,
    PeriodOnlyDep,
    csv_response,
)
from app.db.dependency import SessionDep
from app.models.model import Batch, UserAccount
from app.schemas.admin import BatchOut, ClientUserIn, UserOut
from app.schemas.history import Bucket, HistoryPage, HistorySummary
from app.schemas.reports import BatchReport, ExcursionOut
from app.service.admin import service as admin
from app.service.history.service import (
    batch_history,
    batch_period,
    client_batches,
    room_csv,
    room_summary,
)
from app.service.reports.service import (
    batch_excursions,
    batch_report,
    get_batch,
    report_html,
)

ME_ROUTER = APIRouter(prefix="/api/v1/me", tags=["client"])


def _client_id(user: UserAccount) -> int:
    assert user.client_id is not None  # guaranteed by require_client
    return user.client_id


# --- Batches and their history -----------------------------------------------


@ME_ROUTER.get("/batches", response_model=list[BatchOut])
async def my_batches(user: ClientUser, session: SessionDep) -> list[Batch]:
    return await client_batches(session, _client_id(user))


@ME_ROUTER.get("/batches/{batch_id}/readings")
async def my_batch_history(
    batch_id: int, period: PeriodDep, user: ClientUser, session: SessionDep
) -> HistoryPage:
    """Readings of the batch's room for a chosen period, limited to the time
    the batch was in the room. Without start/end: the batch's whole stay."""
    return await batch_history(
        session,
        _client_id(user),
        batch_id,
        period.start,
        period.end,
        period.limit,
        period.after_id,
    )


@ME_ROUTER.get("/batches/{batch_id}/readings/summary")
async def my_batch_summary(
    batch_id: int,
    period: PeriodOnlyDep,
    user: ClientUser,
    session: SessionDep,
    bucket: BucketQuery = Bucket.HOUR,
) -> HistorySummary:
    room, start, end = await batch_period(
        session, _client_id(user), batch_id, period.start, period.end
    )
    return await room_summary(session, room, start, end, bucket)


@ME_ROUTER.get("/batches/{batch_id}/readings.csv", response_class=StreamingResponse)
async def export_my_batch_history(
    batch_id: int, period: PeriodOnlyDep, user: ClientUser, session: SessionDep
) -> StreamingResponse:
    room, start, end = await batch_period(
        session, _client_id(user), batch_id, period.start, period.end
    )
    return csv_response(
        room_csv(session, room, start, end), f"batch-{batch_id}-readings.csv"
    )


@ME_ROUTER.get("/batches/{batch_id}/alerts")
async def my_batch_alerts(
    batch_id: int, user: ClientUser, session: SessionDep
) -> list[ExcursionOut]:
    """Alerts in the batch's room while the batch was there."""
    batch = await get_batch(session, batch_id, _client_id(user))
    return await batch_excursions(session, batch, datetime.now(UTC))


@ME_ROUTER.get("/batches/{batch_id}/report")
async def my_batch_report(
    batch_id: int, user: ClientUser, session: SessionDep
) -> BatchReport:
    return await batch_report(session, batch_id, _client_id(user), datetime.now(UTC))


@ME_ROUTER.get("/batches/{batch_id}/report.html", response_class=HTMLResponse)
async def my_batch_report_page(
    batch_id: int, user: ClientUser, session: SessionDep
) -> HTMLResponse:
    """The report as a page to print or save as PDF."""
    report = await batch_report(session, batch_id, _client_id(user), datetime.now(UTC))
    return HTMLResponse(report_html(report))


# --- Colleagues' logins ----------------------------------------------------------


@ME_ROUTER.get("/users", response_model=list[UserOut])
async def my_users(user: ClientManager, session: SessionDep) -> list[UserAccount]:
    return await admin.list_client_users(session, _client_id(user))


@ME_ROUTER.post("/users", status_code=status.HTTP_201_CREATED, response_model=UserOut)
async def add_my_user(
    data: ClientUserIn, user: ClientManager, session: SessionDep
) -> UserAccount:
    return await admin.add_client_user(
        session,
        _client_id(user),
        data.email,
        data.password,
        data.can_manage_users,
        actor=user,
    )


@ME_ROUTER.post("/users/{user_id}/deactivate", response_model=UserOut)
async def deactivate_my_user(
    user_id: int, user: ClientManager, session: SessionDep
) -> UserAccount:
    return await admin.set_user_active(
        session, user_id, False, user, client_id=_client_id(user)
    )


@ME_ROUTER.post("/users/{user_id}/reactivate", response_model=UserOut)
async def reactivate_my_user(
    user_id: int, user: ClientManager, session: SessionDep
) -> UserAccount:
    return await admin.set_user_active(
        session, user_id, True, user, client_id=_client_id(user)
    )
