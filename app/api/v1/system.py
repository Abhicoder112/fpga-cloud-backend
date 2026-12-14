from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CurrentUser, SettingsDep
from app.api.responses import USER_AUTH_RESPONSES
from app.constants import (
    API_VERSION,
    APP_NAME,
    APP_VERSION,
    HEARTBEAT_INTERVAL_SECONDS,
    ONLINE_THRESHOLD_SECONDS,
)
from app.schemas.system import (
    CommandSettingsOut,
    FpgaBoardOut,
    SupportedHardwareOut,
    SystemInfoOut,
)
from app.schemas.types import utcnow
from app.services.hardware_catalog import ESP32_MODELS, FPGA_BOARDS

router = APIRouter(prefix="/system", tags=["system"])


@router.get("/info", response_model=SystemInfoOut, summary="Service and contract info", responses=USER_AUTH_RESPONSES)
async def system_info(_user: CurrentUser, settings: SettingsDep) -> SystemInfoOut:
    return SystemInfoOut(
        name=APP_NAME,
        version=APP_VERSION,
        api_version=API_VERSION,
        environment=settings.app_env,
        server_time=utcnow(),
        heartbeat_interval_seconds=HEARTBEAT_INTERVAL_SECONDS,
        online_threshold_seconds=ONLINE_THRESHOLD_SECONDS,
        command=CommandSettingsOut(
            lease_seconds=settings.command_lease_seconds,
            max_attempts=settings.command_max_attempts,
        ),
        supported_hardware=SupportedHardwareOut(
            esp32_models=list(ESP32_MODELS),
            fpga_boards=[FpgaBoardOut(board=b.board, family=b.family, part=b.part) for b in FPGA_BOARDS],
        ),
    )
