"""Command polling, lease/retry handling, acknowledgment, and (internal) enqueueing.
Pure Python: database and repositories are injected."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from app.core.command_state import decide_ack
from app.errors import (
    BadRequestError,
    CommandNotFoundError,
    CommandStateConflictError,
    DeviceNotFoundError,
)
from app.repositories.rows import CommandRow
from app.schemas.text_rules import json_object_problem
from app.services.device_comm import DeviceCommRepository, authenticate_device

if TYPE_CHECKING:
    from app.db.session import Database

# Command types this module understands, with the payload each requires. Later modules (for
# example the update module) register their own types here.
SUPPORTED_COMMAND_TYPES: dict[str, str] = {
    "request_identify": "The ESP32 re-queries the FPGA and posts /identify. Payload must be empty.",
}


class CommandRepository(Protocol):
    async def expire_exhausted(self, conn: Any, *, device_id: str) -> int: ...

    async def claim_next(self, conn: Any, *, device_id: str, lease_seconds: int) -> CommandRow | None: ...

    async def get_for_device(self, conn: Any, *, device_id: str, command_id: str) -> CommandRow | None: ...

    async def complete(
        self, conn: Any, *, command_id: str, status: str, result: dict | None, last_error: str | None
    ) -> None: ...

    async def schedule_retry(
        self, conn: Any, *, command_id: str, delay_seconds: int, result: dict | None, last_error: str | None
    ) -> None: ...

    async def enqueue(
        self, conn: Any, *, device_public_id: str, command_type: str, payload: dict, max_attempts: int
    ) -> str | None: ...


@dataclass(frozen=True)
class AckResult:
    command_id: str
    status: str
    attempts: int


class CommandService:
    def __init__(
        self,
        db: "Database",
        comm_repository: DeviceCommRepository,
        command_repository: CommandRepository,
        *,
        lease_seconds: int,
        max_attempts: int,
        retry_backoff_seconds: int,
    ) -> None:
        self._db = db
        self._comm = comm_repository
        self._commands = command_repository
        self._lease_seconds = lease_seconds
        self._max_attempts = max_attempts
        self._retry_backoff = retry_backoff_seconds

    async def next_command(self, *, credential_hash: str, device_public_id: str) -> CommandRow | None:
        """Lease the oldest available command, if any.

        Everything happens in one transaction. If the response is lost after commit, the command
        stays leased and is offered again when the lease expires, so it is never silently lost."""
        async with self._db.transaction() as conn:
            device = await authenticate_device(
                self._comm, conn, credential_hash=credential_hash, claimed_device_id=device_public_id
            )
            # Commands whose lease expired with no attempts left are finished as failed here.
            await self._commands.expire_exhausted(conn, device_id=device.id)
            return await self._commands.claim_next(
                conn, device_id=device.id, lease_seconds=self._lease_seconds
            )

    async def acknowledge(
        self,
        *,
        credential_hash: str,
        device_public_id: str,
        command_id: str,
        attempt: int,
        outcome: str,
        result: dict | None,
        error_message: str | None,
        retryable: bool,
    ) -> AckResult:
        async with self._db.transaction() as conn:
            device = await authenticate_device(
                self._comm, conn, credential_hash=credential_hash, claimed_device_id=device_public_id
            )
            # Row lock: concurrent acks for the same command are serialised.
            command = await self._commands.get_for_device(conn, device_id=device.id, command_id=command_id)
            if command is None:
                raise CommandNotFoundError()

            decision = decide_ack(
                status=command.status,
                attempts=command.attempts,
                max_attempts=command.max_attempts,
                attempt=attempt,
                outcome=outcome,
                retryable=retryable,
                retry_backoff_seconds=self._retry_backoff,
            )
            if decision.action == "conflict":
                raise CommandStateConflictError(decision.reason)
            if decision.action == "idempotent":
                return AckResult(command_id=command.id, status=command.status, attempts=command.attempts)

            assert decision.new_status is not None
            last_error = error_message if outcome == "failed" else None
            if decision.terminal:
                await self._commands.complete(
                    conn, command_id=command.id, status=decision.new_status, result=result, last_error=last_error
                )
            else:
                assert decision.retry_delay_seconds is not None
                await self._commands.schedule_retry(
                    conn,
                    command_id=command.id,
                    delay_seconds=decision.retry_delay_seconds,
                    result=result,
                    last_error=last_error,
                )
            return AckResult(command_id=command.id, status=decision.new_status, attempts=command.attempts)

    async def enqueue(
        self, *, device_public_id: str, command_type: str, payload: dict | None = None
    ) -> str:
        """Queue a command for a device. Internal API for tests and later modules; there is no
        public HTTP endpoint for it (see endpoint-schemas.md section 8). Returns the command ID."""
        if command_type not in SUPPORTED_COMMAND_TYPES:
            raise BadRequestError(f"Unsupported command type. Supported: {', '.join(SUPPORTED_COMMAND_TYPES)}.")
        payload = payload or {}
        problem = json_object_problem(payload, max_bytes=4096)
        if problem:
            raise BadRequestError(f"Invalid command payload: {problem}.")
        if command_type == "request_identify" and payload:
            raise BadRequestError("request_identify takes no payload.")

        async with self._db.transaction() as conn:
            command_id = await self._commands.enqueue(
                conn,
                device_public_id=device_public_id,
                command_type=command_type,
                payload=payload,
                max_attempts=self._max_attempts,
            )
        if command_id is None:
            raise DeviceNotFoundError()
        return command_id
