"""Application factory.

Run locally:      uvicorn app.main:create_app --factory --reload
Run on Render:    gunicorn "app.main:create_app()" -k uvicorn.workers.UvicornWorker

There is deliberately no module-level `app`, so importing this module (e.g. in tests)
never requires environment variables.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import health
from app.api.v1.router import api_router
from app.config import Settings, get_settings
from app.constants import API_VERSION, APP_NAME, APP_VERSION
from app.core.jwt_verifier import JWTVerifier, make_httpx_jwks_fetcher
from app.db.session import Database
from app.errors import register_exception_handlers
from app.logging_config import configure_logging
from app.middleware import RequestContextMiddleware

DESCRIPTION = """
Backend for the FPGA Cloud MVP.

**Authentication**
- User endpoints: `Authorization: Bearer <Supabase access token>`.
- Device endpoints (ESP32): `Authorization: Device <device credential>`.

Every error uses one envelope: `{"error": {"code", "message", "details"}, "request_id"}`.
The full contract is in `documentation/api/endpoint-schemas.md`.
"""


def build_jwt_verifier(settings: Settings) -> JWTVerifier:
    secret = settings.supabase_jwt_secret.get_secret_value() if settings.supabase_jwt_secret else None
    return JWTVerifier(
        issuer=settings.jwt_issuer,
        audience=settings.supabase_jwt_audience,
        allowed_algorithms=settings.allowed_algorithms,
        fetch_jwks=make_httpx_jwks_fetcher(settings.jwks_url, settings.jwks_fetch_timeout_seconds),
        hs_secret=secret,
        leeway_seconds=settings.jwt_leeway_seconds,
        cache_ttl_seconds=settings.jwks_cache_ttl_seconds,
        min_refresh_interval_seconds=settings.jwks_min_refresh_interval_seconds,
    )


def create_app(
    settings: Settings | None = None,
    *,
    db: Database | None = None,
    jwt_verifier: JWTVerifier | None = None,
    run_startup_checks: bool = True,
) -> FastAPI:
    """Build the application. `db`, `jwt_verifier` and `run_startup_checks` exist so tests
    can inject fakes; production code calls `create_app()` with no arguments."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    owns_database = db is None
    database = db or Database(settings)  # creating the engine does not open a connection

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if run_startup_checks:
            # Fail closed: wrong role, missing schema or unreachable DB stops the process.
            await database.startup_checks()
        try:
            yield
        finally:
            if owns_database:
                await database.dispose()

    docs = settings.enable_docs
    app = FastAPI(
        title=APP_NAME,
        version=APP_VERSION,
        description=DESCRIPTION,
        lifespan=lifespan,
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.state.settings = settings
    app.state.db = database
    app.state.jwt_verifier = jwt_verifier or build_jwt_verifier(settings)

    register_exception_handlers(app)

    if settings.cors_origin_list:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origin_list,
            allow_credentials=False,  # Bearer tokens only; no cookies
            allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
            expose_headers=["X-Request-ID"],
            max_age=600,
        )
    # Added last = outermost: request IDs, size limits and security headers apply to everything.
    app.add_middleware(
        RequestContextMiddleware,
        max_body_bytes=settings.max_request_body_bytes,
        hsts=settings.is_production,
    )

    app.include_router(health.router)
    app.include_router(api_router, prefix=f"/api/{API_VERSION}")
    return app
