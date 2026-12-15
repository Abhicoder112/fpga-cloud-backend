"""FastAPI dependencies shared by all routers."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import Settings
from app.core.jwt_verifier import JWTVerifier, VerifiedUser
from app.supabase.client import SupabaseGateway
from app.errors import UnauthenticatedError

bearer_scheme = HTTPBearer(
    auto_error=False,  # we raise our own 401 with the standard error envelope
    scheme_name="SupabaseUserToken",
    bearerFormat="JWT",
    description="Supabase Auth access token: `Authorization: Bearer <access_token>`.",
)


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


def get_supabase(request: Request) -> SupabaseGateway:
    return request.app.state.supabase


def get_jwt_verifier(request: Request) -> JWTVerifier:
    return request.app.state.jwt_verifier


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
    verifier: Annotated[JWTVerifier, Depends(get_jwt_verifier)],
) -> VerifiedUser:
    if credentials is None or not credentials.credentials:
        raise UnauthenticatedError()
    return await verifier.verify(credentials.credentials)


async def get_access_token(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> str:
    """The caller's raw Supabase access token, forwarded to the data API so RLS applies."""
    if credentials is None or not credentials.credentials:
        raise UnauthenticatedError()
    return credentials.credentials


SettingsDep = Annotated[Settings, Depends(get_settings_dep)]
SupabaseDep = Annotated[SupabaseGateway, Depends(get_supabase)]
AccessTokenDep = Annotated[str, Depends(get_access_token)]
CurrentUser = Annotated[VerifiedUser, Depends(get_current_user)]
