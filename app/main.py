"""FastAPI application entry point."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request, Response

from app import __version__
from app.config import Settings, load_settings
from app.database import initialize_database
from app.services.connection import ConnectionReport, check_connection, log_report

_logger = logging.getLogger("uvicorn.error").getChild("immich_connection")

# Strict defaults; relaxed per route only when a concrete need is documented.
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
    "Cache-Control": "no-store",
}


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the application.

    Configuration is loaded and validated here, so a malformed setting or an
    unreadable secret stops startup instead of hiding behind a green health check.
    Run with ``uvicorn --factory app.main:create_app``.
    """
    settings = settings if settings is not None else load_settings()
    initialize_database(settings.data_dir)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async def run_check() -> None:
            try:
                report = await check_connection(settings)
            except Exception as exc:
                report = ConnectionReport.error(
                    "check_failed", "The connection check failed. Check the application logs."
                )
                _logger.error(
                    "Immich connection check code=check_failed severity=error exception=%s",
                    type(exc).__name__,
                )
            else:
                log_report(report)
            app.state.connection_report = report

        task = asyncio.create_task(run_check())
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(
        lifespan=lifespan,
        title="Immich Memories",
        version=__version__,
        # Interactive API docs load assets from a CDN; disabled to honour the no-CDN rule.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.connection_report = None

    @app.middleware("http")
    async def security_headers(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        # Liveness only. Must never reveal configuration or Immich connectivity details.
        return {"status": "ok"}

    return app
