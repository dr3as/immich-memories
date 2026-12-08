"""FastAPI application entry point."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress

from fastapi import Depends, FastAPI, Request, Response
from sqlalchemy.exc import SQLAlchemyError
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app import __version__
from app.config import Settings, load_settings
from app.core.admin_web import admin_router
from app.core.auth import Auth
from app.core.auth_web import AuthWeb
from app.core.exports_web import exports_router
from app.core.people_web import people_router
from app.core.profiles_web import profiles_router
from app.core.review_web import review_router
from app.database import create_database_engine, initialize_database
from app.services.connection import ConnectionReport, check_connection, log_report
from app.services.exports import ExportManager
from app.services.identity import cancel_identity_checks
from app.services.immich import ImmichClient, ImmichConfigurationError, ImmichTLSConfigurationError
from app.services.review import clean_expired_reviews

_logger = logging.getLogger("uvicorn.error").getChild("immich_connection")

_EXPORT_CLEANUP_INTERVAL = 3600

# Strict defaults; relaxed per route only when a concrete need is documented.
SECURITY_HEADERS: dict[str, str] = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self'; script-src 'self'; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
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
    engine = create_database_engine(settings.data_dir)
    auth = Auth(engine, settings)
    auth.bootstrap()
    auth.clean_expired()
    clean_expired_reviews(engine)
    exports = ExportManager(settings, engine)
    exports.startup()
    web = AuthWeb(auth)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        client: ImmichClient | None = None
        config_error: ConnectionReport | None = None
        if settings.immich_configured:
            try:
                client = ImmichClient(settings)
            except ImmichTLSConfigurationError:
                config_error = ConnectionReport.error(
                    "tls_failed",
                    "Check the Immich certificate and IMMICH_MEMORIES_IMMICH_CA_BUNDLE.",
                )
            except ImmichConfigurationError:
                config_error = ConnectionReport.error(
                    "invalid_configuration", "Check IMMICH_MEMORIES_IMMICH_URL and the API key."
                )
        app.state.immich_client = client

        async def run_check() -> None:
            try:
                report = config_error or await check_connection(settings, client)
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

        async def clean_sessions() -> None:
            while True:
                await asyncio.sleep(1800)
                try:
                    await asyncio.to_thread(auth.clean_expired)
                    await asyncio.to_thread(clean_expired_reviews, engine)
                except (SQLAlchemyError, OSError) as exc:
                    _logger.error("Periodic cleanup failed (%s)", type(exc).__name__)

        async def clean_exports() -> None:
            while True:
                await asyncio.sleep(_EXPORT_CLEANUP_INTERVAL)
                try:
                    await asyncio.to_thread(exports.cleanup)
                except (SQLAlchemyError, OSError) as exc:
                    _logger.error("Periodic export cleanup failed (%s)", type(exc).__name__)

        tasks = (
            asyncio.create_task(run_check()),
            asyncio.create_task(clean_sessions()),
            asyncio.create_task(clean_exports()),
        )
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            try:
                for task in tasks:
                    with suppress(asyncio.CancelledError):
                        await task
            finally:
                app.state.immich_client = None
                try:
                    await exports.shutdown()
                    if client is not None:
                        try:
                            await cancel_identity_checks(client)
                        finally:
                            await client.aclose()
                finally:
                    engine.dispose()

    app = FastAPI(
        lifespan=lifespan,
        dependencies=[Depends(web.guard)],
        title="Immich Memories",
        version=__version__,
        # Interactive API docs load assets from a CDN; disabled to honour the no-CDN rule.
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings
    app.state.connection_report = None
    app.state.immich_client = None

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

    web.install(app)
    app.include_router(admin_router(web, exports.directory))
    app.include_router(exports_router(web, exports))
    app.include_router(people_router(web, engine))
    app.include_router(profiles_router(web, engine))
    app.include_router(review_router(web, settings, engine))
    if settings.trusted_proxies:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.trusted_proxies)
    return app
