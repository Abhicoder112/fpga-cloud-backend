"""Aggregates all /api/v1 routers. Part 6 adds the command endpoints to device_comm."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import projects, system, users

api_router = APIRouter()
api_router.include_router(users.router)
api_router.include_router(system.router)
api_router.include_router(projects.router)
# Phase 2 (not yet ported to Supabase): devices, device status, heartbeat, commands.
