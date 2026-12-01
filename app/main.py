import logging

from fastapi import FastAPI, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.v1.readings.router import READINGS_ROUTER

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logger = logging.getLogger(__name__)

app = FastAPI(title="Cold Storage Monitoring API")
app.include_router(READINGS_ROUTER)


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
