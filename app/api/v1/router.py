"""Aggregates all /api/v1 routers. Part 6 adds the command endpoints to device_comm."""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1 import device_comm, devices, projects, system, users

api_router = APIRouter()
api_router.include_router(users.router)
api_router.include_router(system.router)
api_router.include_router(projects.router)
api_router.include_router(devices.project_router)
api_router.include_router(device_comm.router)
api_router.include_router(devices.router)
