"""Supabase user-token verification (JWKS with a controlled algorithm allowlist).

Rules (documentation/api/endpoint-schemas.md section 6.4):
- The header `alg` may only select from the configured allowlist; 'none' can never be
  configured. Exactly one algorithm is passed to PyJWT per verification.
- Asymmetric tokens need a `kid`; the key comes from the Supabase JWKS and its type must
  be compatible with the algorithm (an EC key cannot verify an RS256 token, etc.).
- HS256 is used only if explicitly allowed AND a secret is configured. The shared secret
  is never used to verify an asymmetric algorithm and vice versa (no algorithm confusion).
- Required claims: exp, iss, aud, sub (UUID); role must be 'authenticated'; anonymous
  Supabase users are refused with 403.
- JWKS handling: cached with a TTL, refreshed at most once per minimum interval when an
  unknown kid shows up (so garbage kids cannot hammer the endpoint), stale keys are used
  for a bounded time if a refresh fails, and a refresh replaces the whole key set so
  rotated-out keys disappear.

This module depends only on PyJWT, the standard library and app.errors/app.core.ids, so
it can be unit-tested with a fake JWKS fetcher (no network).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import jwt
from jwt import PyJWK

from app.core.ids import parse_uuid
from app.errors import (
    AuthUnavailableError,
    ForbiddenError,
    InvalidTokenError,
    TokenExpiredError,
)

logger = logging.getLogger("fpga_cloud.auth")

JwksFetcher = Callable[[], Awaitable[dict[str, Any]]]

SYMMETRIC_ALGORITHMS = frozenset({"HS256"})
_MAX_TOKEN_LENGTH = 8192
_MAX_KID_LENGTH = 128
_MAX_JWKS_BYTES = 65_536
_MAX_STALE_SECONDS = 86_400  # keep using cached keys at most this long past the TTL if refresh fails
_REQUIRED_CLAIMS = ["exp", "iss", "aud", "sub"]

_RSA_ALGORITHMS = frozenset({"RS256", "RS384", "RS512"})
_EC_CURVE_ALGORITHM = {"P-256": "ES256", "P-384": "ES384", "P-521": "ES512"}


@dataclass(frozen=True)
class VerifiedUser:
    id: str
    email: str | None
    role: str
    expires_at: datetime
    is_anonymous: bool = False


@dataclass(frozen=True)
class _JwkEntry:
    key: Any
    compatible_algorithms: frozenset[str]


def make_httpx_jwks_fetcher(url: str, timeout_seconds: float) -> JwksFetcher:
    """Default fetcher. httpx is imported lazily so unit tests need no HTTP stack."""

    async def fetch() -> dict[str, Any]:
        import httpx

        async with httpx.AsyncClient(timeout=timeout_seconds, follow_redirects=False) as client:
            response = await client.get(url, headers={"Accept": "application/json"})
            response.raise_for_status()
            if len(response.content) > _MAX_JWKS_BYTES:
                raise ValueError("JWKS response is unexpectedly large")
            document = response.json()
        if not isinstance(document, dict):
            raise ValueError("JWKS response is not a JSON object")
        return document

    return fetch


def _compatible_algorithms(jwk: dict[str, Any]) -> tuple[str, frozenset[str]] | None:
    """Map a JWK to (PyJWT algorithm used to load it, algorithms it may verify)."""
    kty = jwk.get("kty")
    declared = jwk.get("alg")
    if kty == "EC":
        algorithm = _EC_CURVE_ALGORITHM.get(jwk.get("crv"))
        if algorithm is None or (declared is not None and declared != algorithm):
            return None
        return algorithm, frozenset({algorithm})
    if kty == "RSA":
        if declared is not None:
            if declared not in _RSA_ALGORITHMS:
                return None
            return declared, frozenset({declared})
        return "RS256", _RSA_ALGORITHMS
    if kty == "OKP" and jwk.get("crv") == "Ed25519":
        if declared is not None and declared != "EdDSA":
            return None
        return "EdDSA", frozenset({"EdDSA"})
    return None


class JWTVerifier:
    def __init__(
        self,
        *,
        issuer: str,
        audience: str,
        allowed_algorithms: tuple[str, ...],
        fetch_jwks: JwksFetcher,
        hs_secret: str | None = None,
        leeway_seconds: int = 5,
        cache_ttl_seconds: int = 600,
        min_refresh_interval_seconds: int = 30,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not allowed_algorithms:
            raise ValueError("allowed_algorithms must not be empty")
        if "none" in {a.lower() for a in allowed_algorithms}:
            raise ValueError("The 'none' algorithm can never be allowed")
        if any(a in SYMMETRIC_ALGORITHMS for a in allowed_algorithms) and not hs_secret:
            raise ValueError("A symmetric algorithm is allowed but no secret is configured")
        self._issuer = issuer
        self._audience = audience
        self._allowed = tuple(allowed_algorithms)
        self._fetch_jwks = fetch_jwks
        self._hs_secret = hs_secret
        self._leeway = leeway_seconds
        self._ttl = cache_ttl_seconds
        self._min_refresh = min_refresh_interval_seconds
        self._clock = clock

        self._keys: dict[str, _JwkEntry] = {}
        self._fetched_at: float | None = None
        self._last_attempt: float | None = None
        self._last_fetch_failed = False
        self._lock = asyncio.Lock()

    # ------------------------------------------------------------------ public API

    async def verify(self, token: str) -> VerifiedUser:
        if not isinstance(token, str) or not token or len(token) > _MAX_TOKEN_LENGTH or token.count(".") != 2:
            raise InvalidTokenError()

        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError as exc:
            raise InvalidTokenError() from exc

        algorithm = header.get("alg")
        if not isinstance(algorithm, str) or algorithm not in self._allowed:
            raise InvalidTokenError("The token's signing algorithm is not accepted.")

        if algorithm in SYMMETRIC_ALGORITHMS:
            key: Any = self._hs_secret
        else:
            kid = header.get("kid")
            if not isinstance(kid, str) or not kid or len(kid) > _MAX_KID_LENGTH:
                raise InvalidTokenError()
            key = await self._get_key(kid, algorithm)

        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=self._audience,
                issuer=self._issuer,
                leeway=self._leeway,
                options={"require": _REQUIRED_CLAIMS},
            )
        except jwt.ExpiredSignatureError as exc:
            raise TokenExpiredError() from exc
        except jwt.PyJWTError as exc:
            raise InvalidTokenError() from exc

        return self._user_from_claims(claims)

    # ------------------------------------------------------------------ claims

    @staticmethod
    def _user_from_claims(claims: dict[str, Any]) -> VerifiedUser:
        user_id = parse_uuid(claims.get("sub")) if isinstance(claims.get("sub"), str) else None
        if user_id is None:
            raise InvalidTokenError()
        if claims.get("role") != "authenticated":
            raise InvalidTokenError("The token does not belong to an authenticated user.")
        if claims.get("is_anonymous") is True:
            raise ForbiddenError("Anonymous users are not allowed.")
        email = claims.get("email")
        exp = claims.get("exp")
        if not isinstance(exp, (int, float)) or isinstance(exp, bool):
            raise InvalidTokenError()
        return VerifiedUser(
            id=user_id,
            email=email if isinstance(email, str) and email else None,
            role="authenticated",
            expires_at=datetime.fromtimestamp(exp, tz=timezone.utc),
        )

    # ------------------------------------------------------------------ JWKS cache

    def _is_fresh(self, now: float) -> bool:
        return self._fetched_at is not None and (now - self._fetched_at) < self._ttl

    def _is_usable_when_stale(self, now: float) -> bool:
        return self._fetched_at is not None and (now - self._fetched_at) < (self._ttl + _MAX_STALE_SECONDS)

    def _select(self, entry: _JwkEntry, algorithm: str) -> Any:
        if algorithm not in entry.compatible_algorithms:
            raise InvalidTokenError("The signing key does not match the token's algorithm.")
        return entry.key

    async def _get_key(self, kid: str, algorithm: str) -> Any:
        now = self._clock()
        entry = self._keys.get(kid)
        if entry is not None and self._is_fresh(now):
            return self._select(entry, algorithm)

        async with self._lock:
            now = self._clock()
            entry = self._keys.get(kid)
            if entry is not None and self._is_fresh(now):
                return self._select(entry, algorithm)

            can_refresh = self._last_attempt is None or (now - self._last_attempt) >= self._min_refresh
            if can_refresh:
                await self._refresh(now)
                entry = self._keys.get(kid)

            if entry is not None and (self._is_fresh(self._clock()) or self._is_usable_when_stale(self._clock())):
                return self._select(entry, algorithm)

            if self._last_fetch_failed or self._fetched_at is None:
                raise AuthUnavailableError()
            raise InvalidTokenError("Unknown signing key.")

    async def _refresh(self, now: float) -> None:
        self._last_attempt = now
        try:
            document = await self._fetch_jwks()
            keys = self._parse_jwks(document)
        except Exception as exc:  # network, HTTP status, JSON or shape errors
            logger.warning("JWKS refresh failed: %s", type(exc).__name__)
            self._last_fetch_failed = True
            return
        self._keys = keys
        self._fetched_at = now
        self._last_fetch_failed = False

    @staticmethod
    def _parse_jwks(document: dict[str, Any]) -> dict[str, _JwkEntry]:
        raw_keys = document.get("keys")
        if not isinstance(raw_keys, list):
            raise ValueError("JWKS has no 'keys' list")
        parsed: dict[str, _JwkEntry] = {}
        for jwk in raw_keys:
            if not isinstance(jwk, dict):
                continue
            kid = jwk.get("kid")
            if not isinstance(kid, str) or not kid:
                continue
            if jwk.get("use") not in (None, "sig"):
                continue
            mapped = _compatible_algorithms(jwk)
            if mapped is None:
                continue
            load_algorithm, compatible = mapped
            try:
                parsed[kid] = _JwkEntry(key=PyJWK(jwk, load_algorithm).key, compatible_algorithms=compatible)
            except jwt.PyJWTError:
                continue
        if not parsed:
            raise ValueError("JWKS contained no usable signing keys")
        return parsed
