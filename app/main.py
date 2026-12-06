import asyncio
import contextlib
import logging
import time
import uuid
from contextlib import asynccontextmanager

import redis
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.config import settings
from app.core.errors import AppError
from app.core.logging import request_id_var, setup_logging
from app.core.redis import get_redis
from app.database.session import SessionLocal
from app.routers import appointments, auth, professionals, services
from app.services.reminder_service import reminder_loop

setup_logging()
logger = logging.getLogger("slotwise")


@asynccontextmanager
async def lifespan(app: FastAPI):
    task = asyncio.create_task(reminder_loop()) if settings.reminders_enabled else None
    yield
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    title="SlotWise",
    description="Appointment booking API: professionals, availability, "
    "conflict-safe booking, reminders.",
    version="2.0.0",
    lifespan=lifespan,
)

app.include_router(auth.router)
app.include_router(services.router)
app.include_router(professionals.router)
app.include_router(appointments.router)


# --- request logging + request id ---


@app.middleware("http")
async def request_context(request: Request, call_next):
    # Reuse the caller's id if a proxy/client sent one, so one request can
    # be followed across services; otherwise make one up.
    request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
    token = request_id_var.set(request_id)
    started = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("unhandled error", extra={"path": request.url.path})
        response = JSONResponse(
            status_code=500,
            content={"detail": "Internal server error", "code": "INTERNAL_ERROR"},
        )
    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    response.headers["X-Request-ID"] = request_id
    logger.info(
        "request completed",
        extra={
            "method": request.method,
            "path": request.url.path,
            "status_code": response.status_code,
            "duration_ms": duration_ms,
        },
    )
    request_id_var.reset(token)
    return response


# --- one error format for every failure ---
#
#   {"detail": "<message>", "code": "<MACHINE_CODE>", ...}
#
# `detail` is kept (FastAPI's default key) so existing clients still work;
# `code` is what a client should branch on.

_HTTP_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
}


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    content = {"detail": exc.message, "code": exc.code}
    if exc.details:
        content["details"] = exc.details
    if exc.status_code >= 500:
        logger.error("application error", extra={"code": exc.code})
    return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(request: Request, exc: StarletteHTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail, "code": _HTTP_CODES.get(exc.status_code, "HTTP_ERROR")},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    errors = [
        {"field": ".".join(str(p) for p in err["loc"]), "message": err["msg"]}
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content=jsonable_encoder(
            {"detail": "Request validation failed", "code": "VALIDATION_ERROR", "errors": errors}
        ),
    )


# --- health ---


@app.get("/", tags=["health"])
def root():
    return {"message": "SlotWise API is running"}


@app.get("/health", tags=["health"])
def health():
    """Readiness check: is the database reachable, and is Redis?"""
    checks = {"database": "ok", "redis": "disabled"}
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception:
        checks["database"] = "unavailable"

    client = get_redis()
    if client is not None:
        try:
            client.ping()
            checks["redis"] = "ok"
        except redis.RedisError:
            # Degraded, not down: the API works without Redis.
            checks["redis"] = "unavailable"

    healthy = checks["database"] == "ok"
    return JSONResponse(
        status_code=200 if healthy else 503,
        content={"status": "ok" if healthy else "unavailable", **checks},
    )
