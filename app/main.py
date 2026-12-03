import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.ops import OPS_ROUTER
from app.api.v1.admin.router import ADMIN_ROUTER
from app.api.v1.alerts.router import ACK_ROUTER, ALERTS_ROUTER
from app.api.v1.auth.router import AUTH_ROUTER
from app.api.v1.me.router import ME_ROUTER
from app.api.v1.readings.router import READINGS_ROUTER
from app.api.v1.rooms.router import ROOMS_ROUTER
from app.config.settings import settings
from app.db.engine import async_engine
from app.service.errors import ConflictError, InvalidRequestError, NotFoundError

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    yield
    # Close all pooled database connections on shutdown.
    await async_engine.dispose()


app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)
app.include_router(OPS_ROUTER)
app.include_router(AUTH_ROUTER)
app.include_router(READINGS_ROUTER)
app.include_router(ROOMS_ROUTER)
app.include_router(ACK_ROUTER)  # before ALERTS_ROUTER: no login needed
app.include_router(ALERTS_ROUTER)
app.include_router(ADMIN_ROUTER)
app.include_router(ME_ROUTER)


@app.exception_handler(RequestValidationError)
async def log_rejected_request(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # R1: a bad message is rejected (422) and logged, not stored.
    logger.warning("rejected %s %s: %s", request.method, request.url.path, exc.errors())
    return await request_validation_exception_handler(request, exc)


_ERROR_STATUS: dict[type[Exception], int] = {
    NotFoundError: status.HTTP_404_NOT_FOUND,
    ConflictError: status.HTTP_409_CONFLICT,
    InvalidRequestError: status.HTTP_422_UNPROCESSABLE_CONTENT,
}


async def service_error(_request: Request, exc: Exception) -> JSONResponse:
    return JSONResponse({"detail": str(exc)}, status_code=_ERROR_STATUS[type(exc)])


for _error in _ERROR_STATUS:
    app.add_exception_handler(_error, service_error)
