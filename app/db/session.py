"""Async database access using SQLAlchemy Core + asyncpg.

The backend connects as the restricted role created by migrations/001_init.sql
(fpga_cloud_app). `Database.startup_checks()` refuses to run in production if the
connected role is a superuser or can bypass row-level security, so an operator
cannot accidentally point the backend at the `postgres` or service-role login.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from app.config import Settings
from app.constants import DB_SCHEMA, EXPECTED_SCHEMA_VERSION
from app.errors import DatabaseUnavailableError

logger = logging.getLogger("fpga_cloud.db")

# Errors that mean "the database could not serve this request". Constraint or
# programming errors are deliberately NOT in this tuple: they are bugs or expected
# conflicts and must surface as such.
_UNAVAILABLE_ERRORS: tuple[type[BaseException], ...] = (
    OperationalError,
    InterfaceError,
    PoolTimeoutError,
    asyncio.TimeoutError,
    TimeoutError,
    OSError,
)


def build_connect_args(settings: Settings) -> dict[str, Any]:
    """Driver arguments derived from settings. Pure function (unit-tested)."""
    args: dict[str, Any] = {}

    mode = settings.database_ssl_mode
    if mode == "disable":
        args["ssl"] = "disable"
    elif mode == "require":
        args["ssl"] = "require"  # encrypted, certificate not verified
    else:  # verify-full
        context = ssl.create_default_context(cafile=settings.database_ssl_root_cert or None)
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        args["ssl"] = context

    if settings.database_disable_prepared_statements:
        # Required behind a transaction-mode pooler (pgbouncer/Supavisor, port 6543).
        args["statement_cache_size"] = 0
        args["prepared_statement_cache_size"] = 0
        args["prepared_statement_name_func"] = lambda: f"__asyncpg_{uuid4()}__"
    return args


class Database:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._statement_timeout_ms = str(settings.database_statement_timeout_ms)
        self.engine: AsyncEngine = create_async_engine(
            settings.database_url.get_secret_value(),
            pool_size=settings.database_pool_size,
            max_overflow=settings.database_max_overflow,
            pool_timeout=settings.database_pool_timeout_seconds,
            pool_pre_ping=True,
            pool_recycle=1800,
            connect_args=build_connect_args(settings),
        )

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        """One database transaction. Commits on success, rolls back on any exception.

        Infrastructure failures become DatabaseUnavailableError (HTTP 503). Other
        exceptions (including ApiError raised by service code and integrity errors)
        propagate unchanged.
        """
        try:
            async with self.engine.begin() as conn:
                # Per-transaction timeout; works through transaction-mode poolers
                # (startup parameters do not).
                await conn.execute(
                    text("SELECT set_config('statement_timeout', :ms, true)"),
                    {"ms": self._statement_timeout_ms},
                )
                yield conn
        except _UNAVAILABLE_ERRORS as exc:
            logger.error("Database unavailable: %s", type(exc).__name__)
            raise DatabaseUnavailableError() from exc

    async def ping(self) -> None:
        async with self.transaction() as conn:
            await conn.execute(text("SELECT 1"))

    async def verify_restricted_role(self) -> None:
        """Fail closed if the connected role is more powerful than the app needs."""
        async with self.transaction() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT current_user AS role_name, rolsuper, rolbypassrls, "
                        "rolcreaterole, rolcreatedb, rolreplication "
                        "FROM pg_roles WHERE rolname = current_user"
                    )
                )
            ).mappings().first()
        if row is None:
            raise RuntimeError("Could not inspect the connected database role.")

        privileged = [
            label
            for label, flag in (
                ("SUPERUSER", row["rolsuper"]),
                ("BYPASSRLS", row["rolbypassrls"]),
                ("CREATEROLE", row["rolcreaterole"]),
                ("CREATEDB", row["rolcreatedb"]),
                ("REPLICATION", row["rolreplication"]),
            )
            if flag
        ]
        if not privileged:
            logger.info("Database role '%s' has no elevated attributes.", row["role_name"])
            return

        message = (
            f"Database role '{row['role_name']}' has elevated attributes "
            f"({', '.join(privileged)}). Connect as the restricted fpga_cloud_app role "
            "created by migrations/001_init.sql."
        )
        if self._settings.allow_privileged_db_role and not self._settings.is_production:
            logger.warning("%s Continuing because ALLOW_PRIVILEGED_DB_ROLE=true.", message)
            return
        raise RuntimeError(message)

    async def verify_schema(self) -> None:
        try:
            async with self.transaction() as conn:
                found = (
                    await conn.execute(
                        text(f"SELECT 1 FROM {DB_SCHEMA}.schema_migrations WHERE version = :v"),
                        {"v": EXPECTED_SCHEMA_VERSION},
                    )
                ).first()
        except DBAPIError as exc:
            raise RuntimeError(
                "The fpga_cloud schema is missing or not accessible to the application role. "
                "Apply migrations/001_init.sql."
            ) from exc
        if found is None:
            raise RuntimeError(f"Database schema version {EXPECTED_SCHEMA_VERSION} is not recorded.")

    async def startup_checks(self) -> None:
        await self.verify_restricted_role()
        await self.verify_schema()

    async def dispose(self) -> None:
        await self.engine.dispose()
