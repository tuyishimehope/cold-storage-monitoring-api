import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.v1.readings.router import READINGS_ROUTER
from app.api.v1.rooms.router import ROOMS_ROUTER
from app.config.settings import settings
from app.db.engine import async_engine

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    yield
    # Close all pooled database connections on shutdown.
    await async_engine.dispose()


app = FastAPI(title=settings.APP_NAME, lifespan=lifespan)
app.include_router(READINGS_ROUTER)
app.include_router(ROOMS_ROUTER)


@app.exception_handler(RequestValidationError)
async def log_rejected_request(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    # R1: a bad message is rejected (422) and logged, not stored.
    logger.warning("rejected %s %s: %s", request.method, request.url.path, exc.errors())
    return await request_validation_exception_handler(request, exc)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "live"}
