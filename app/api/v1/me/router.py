"""What a logged-in client may see: their own batches and their history."""

from fastapi import APIRouter

from app.api.v1.auth.dependency import ClientUser
from app.api.v1.history_params import PeriodDep
from app.db.dependency import SessionDep
from app.models.model import Batch
from app.schemas.admin import BatchOut
from app.schemas.history import HistoryPage
from app.service.history.service import batch_history, client_batches

ME_ROUTER = APIRouter(prefix="/api/v1/me", tags=["client"])


@ME_ROUTER.get("/batches", response_model=list[BatchOut])
async def my_batches(user: ClientUser, session: SessionDep) -> list[Batch]:
    assert user.client_id is not None  # guaranteed by require_client
    return await client_batches(session, user.client_id)


@ME_ROUTER.get("/batches/{batch_id}/readings")
async def my_batch_history(
    batch_id: int, period: PeriodDep, user: ClientUser, session: SessionDep
) -> HistoryPage:
    """Readings of the batch's room for a chosen period, limited to the time
    the batch was in the room. Without start/end: the batch's whole stay."""
    assert user.client_id is not None
    return await batch_history(
        session,
        user.client_id,
        batch_id,
        period.start,
        period.end,
        period.limit,
        period.after_id,
    )
