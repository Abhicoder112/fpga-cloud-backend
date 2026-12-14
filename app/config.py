"""Application settings, loaded from environment variables (and an optional .env file).

Validation here is intentionally strict so that an unsafe production configuration
fails at startup instead of at runtime.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ASYMMETRIC_ALGORITHMS = frozenset({"ES256", "ES384", "RS256", "RS384", "RS512", "EdDSA"})
SYMMETRIC_ALGORITHMS = frozenset({"HS256"})
SUPPORTED_JWT_ALGORITHMS = ASYMMETRIC_ALGORITHMS | SYMMETRIC_ALGORITHMS

_BASE_URL_RE = re.compile(r"^https?://[^/\s?#]+$")
_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?$")
_MIN_HS_SECRET_LENGTH = 32


def _split_csv(value: str) -> list[str]:
    seen: list[str] = []
    for part in value.split(","):
        item = part.strip()
        if item and item not in seen:
            seen.append(item)
    return seen


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # General
    app_env: Literal["local", "test", "production"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    enable_docs: bool = True
    cors_origins: str = ""
    max_request_body_bytes: int = Field(65536, ge=1024, le=1_048_576)

    # Supabase Auth
    supabase_url: str
    supabase_jwks_url: str | None = None
    supabase_jwt_issuer: str | None = None
    supabase_jwt_audience: str = "authenticated"
    supabase_jwt_secret: SecretStr | None = None
    jwt_allowed_algorithms: str = "ES256,RS256"
    jwt_leeway_seconds: int = Field(5, ge=0, le=120)
    jwks_cache_ttl_seconds: int = Field(600, ge=30, le=86_400)
    jwks_min_refresh_interval_seconds: int = Field(30, ge=1, le=3_600)
    jwks_fetch_timeout_seconds: float = Field(5.0, gt=0, le=30)

    # Database
    database_url: SecretStr
    database_ssl_mode: Literal["disable", "require", "verify-full"] = "require"
    database_ssl_root_cert: str | None = None
    database_pool_size: int = Field(5, ge=1, le=50)
    database_max_overflow: int = Field(5, ge=0, le=50)
    database_pool_timeout_seconds: float = Field(10.0, gt=0, le=60)
    database_statement_timeout_ms: int = Field(10_000, ge=100, le=120_000)
    database_disable_prepared_statements: bool = False
    allow_privileged_db_role: bool = False

    # Device commands
    command_lease_seconds: int = Field(60, ge=10, le=600)
    command_max_attempts: int = Field(3, ge=1, le=10)
    command_retry_backoff_seconds: int = Field(15, ge=0, le=3_600)

    @field_validator(
        "supabase_jwks_url",
        "supabase_jwt_issuer",
        "supabase_jwt_secret",
        "database_ssl_root_cert",
        mode="before",
    )
    @classmethod
    def _empty_string_is_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_combinations(self) -> "Settings":
        production = self.app_env == "production"

        # Supabase URL
        base = self.supabase_url.strip().rstrip("/")
        if not _BASE_URL_RE.match(base):
            raise ValueError("SUPABASE_URL must look like https://<project-ref>.supabase.co")
        if production and not base.startswith("https://"):
            raise ValueError("SUPABASE_URL must use https in production")
        self.supabase_url = base

        if self.supabase_jwks_url and production and not self.supabase_jwks_url.startswith("https://"):
            raise ValueError("SUPABASE_JWKS_URL must use https in production")

        # JWT algorithms: explicit allowlist, 'none' never accepted.
        algorithms = _split_csv(self.jwt_allowed_algorithms)
        if not algorithms:
            raise ValueError("JWT_ALLOWED_ALGORITHMS must list at least one algorithm")
        unsupported = [a for a in algorithms if a not in SUPPORTED_JWT_ALGORITHMS]
        if unsupported:
            raise ValueError(
                "Unsupported JWT algorithm(s): "
                + ", ".join(unsupported)
                + ". Supported: "
                + ", ".join(sorted(SUPPORTED_JWT_ALGORITHMS))
            )
        if any(a in SYMMETRIC_ALGORITHMS for a in algorithms):
            secret = self.supabase_jwt_secret
            if secret is None:
                raise ValueError("HS256 is listed in JWT_ALLOWED_ALGORITHMS but SUPABASE_JWT_SECRET is not set")
            if len(secret.get_secret_value()) < _MIN_HS_SECRET_LENGTH:
                raise ValueError("SUPABASE_JWT_SECRET must be at least 32 characters")

        # CORS
        origins = _split_csv(self.cors_origins)
        for origin in origins:
            if origin == "*":
                if production:
                    raise ValueError("CORS_ORIGINS must not contain '*' in production")
            elif not _ORIGIN_RE.match(origin):
                raise ValueError(
                    "CORS_ORIGINS entries must be exact origins such as https://app.example.com"
                )

        # Database
        if not self.database_url.get_secret_value().startswith("postgresql+asyncpg://"):
            raise ValueError("DATABASE_URL must start with postgresql+asyncpg://")
        if production and self.database_ssl_mode == "disable":
            raise ValueError("DATABASE_SSL_MODE=disable is not allowed in production")
        if production and self.allow_privileged_db_role:
            raise ValueError("ALLOW_PRIVILEGED_DB_ROLE is not allowed in production")
        return self

    # Derived values -----------------------------------------------------------

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def jwks_url(self) -> str:
        return self.supabase_jwks_url or f"{self.supabase_url}/auth/v1/.well-known/jwks.json"

    @property
    def jwt_issuer(self) -> str:
        return self.supabase_jwt_issuer or f"{self.supabase_url}/auth/v1"

    @property
    def allowed_algorithms(self) -> tuple[str, ...]:
        return tuple(_split_csv(self.jwt_allowed_algorithms))

    @property
    def cors_origin_list(self) -> list[str]:
        return _split_csv(self.cors_origins)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # required fields come from the environment
