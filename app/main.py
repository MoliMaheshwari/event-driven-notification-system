from __future__ import annotations

import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api import admin, auth, health, inbox, notifications, stats
from app.config import settings
from app.monitoring.logging import configure_logging, correlation_id_ctx, get_logger
from app.monitoring.metrics import HTTP_REQUESTS_TOTAL

logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configure_logging()
    settings.validate_startup_configuration()
    logger.info("Notification Service starting", extra={"context": {"env": settings.APP_ENV}})
    yield
    logger.info("Notification Service shutting down")


def create_app() -> FastAPI:
    application = FastAPI(
        title=settings.APP_NAME,
        version="2.0.0",
        lifespan=lifespan,
    )

    @application.middleware("http")
    async def request_context_and_limits_middleware(request: Request, call_next):
        cid = request.headers.get("X-Correlation-ID") or uuid.uuid4().hex
        request.state.correlation_id = cid
        token = correlation_id_ctx.set(cid)

        content_length = request.headers.get("content-length")
        if content_length is not None:
            try:
                if int(content_length) > settings.MAX_REQUEST_BODY_BYTES:
                    correlation_id_ctx.reset(token)
                    return JSONResponse(
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        content={
                            "error": {
                                "code": "PAYLOAD_TOO_LARGE",
                                "message": f"Request body exceeds maximum {settings.MAX_REQUEST_BODY_BYTES} bytes",
                                "correlation_id": cid,
                            }
                        },
                    )
            except ValueError:
                pass

        body = await request.body()
        if len(body) > settings.MAX_REQUEST_BODY_BYTES:
            correlation_id_ctx.reset(token)
            return JSONResponse(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                content={
                    "error": {
                        "code": "PAYLOAD_TOO_LARGE",
                        "message": f"Request body exceeds maximum {settings.MAX_REQUEST_BODY_BYTES} bytes",
                        "correlation_id": cid,
                    }
                },
            )

        start = time.monotonic()
        try:
            response = await call_next(request)
        finally:
            correlation_id_ctx.reset(token)

        elapsed_ms = int((time.monotonic() - start) * 1000)
        response.headers["X-Correlation-ID"] = cid
        HTTP_REQUESTS_TOTAL.labels(
            method=request.method,
            path=request.url.path,
            status_code=str(response.status_code),
        ).inc()
        logger.info(
            "HTTP request completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": elapsed_ms,
                "correlation_id": cid,
            },
        )
        return response

    @application.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        cid = getattr(request.state, "correlation_id", None)
        return JSONResponse(
            status_code=exc.status_code,
            headers=exc.headers,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": exc.detail,
                    "correlation_id": cid,
                }
            },
        )

    @application.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        cid = getattr(request.state, "correlation_id", None)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed",
                    "details": exc.errors(),
                    "correlation_id": cid,
                }
            },
        )

    @application.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        cid = getattr(request.state, "correlation_id", None)
        logger.exception(
            "Unhandled application error",
            extra={"correlation_id": cid, "error_category": "INTERNAL_ERROR"},
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "error": {
                    "code": "INTERNAL_SERVER_ERROR",
                    "message": "An unexpected error occurred",
                    "correlation_id": cid,
                }
            },
        )

    application.include_router(health.router)
    application.include_router(auth.router)
    application.include_router(notifications.router)
    application.include_router(inbox.router)
    application.include_router(stats.router)
    application.include_router(admin.router)

    return application


app = create_app()
