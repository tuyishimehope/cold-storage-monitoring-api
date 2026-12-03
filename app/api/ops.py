"""Health, readiness and metrics, for load balancers and monitoring.
No login: they expose only aggregate numbers."""

from datetime import UTC, datetime

from fastapi import APIRouter
from fastapi.responses import JSONResponse, PlainTextResponse

from app.db.dependency import SessionDep
from app.service.ops.service import checker_status, database_ready, metrics_text

OPS_ROUTER = APIRouter(tags=["ops"])


@OPS_ROUTER.get("/health")
def health() -> dict[str, str]:
    """The process is up (says nothing about the database)."""
    return {"status": "live"}


@OPS_ROUTER.get("/ready")
async def ready(session: SessionDep) -> JSONResponse:
    """Ready for traffic: the database answers. 503 otherwise."""
    if await database_ready(session):
        return JSONResponse({"status": "ready"})
    return JSONResponse({"status": "database unavailable"}, status_code=503)


@OPS_ROUTER.get("/health/checker")
async def checker_health(session: SessionDep) -> JSONResponse:
    """Is the checker running? Point an outside monitor at this: if the
    checker stops, silent sensors and escalations go unnoticed. 503 when it
    hasn't run recently or its last run failed."""
    alive, last_run, error = await checker_status(session, datetime.now(UTC))
    body = {
        "status": "ok" if alive else "down",
        "last_run_at": last_run.isoformat() if last_run else None,
        "last_error": error,
    }
    return JSONResponse(body, status_code=200 if alive else 503)


@OPS_ROUTER.get("/metrics", response_class=PlainTextResponse)
async def metrics(session: SessionDep) -> PlainTextResponse:
    return PlainTextResponse(
        await metrics_text(session, datetime.now(UTC)),
        media_type="text/plain; version=0.0.4",
    )
