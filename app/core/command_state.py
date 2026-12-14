"""Command acknowledgment rules (documentation/api/endpoint-schemas.md section 6.1).
Standard library only, so the state machine is unit-tested without a database.

States: pending -> leased -> succeeded | failed, or leased -> pending (retryable failure).
Lease expiry is time-based: a `leased` row whose lease has passed is simply offered again by the
next poll (or failed there if its attempts are exhausted).

At-least-once delivery: a command can run more than once, so device handlers must be idempotent.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Action = Literal["apply", "idempotent", "conflict"]


@dataclass(frozen=True)
class AckDecision:
    action: Action
    new_status: str | None = None  # status after "apply"
    terminal: bool = False  # apply as a finished command (completed_at set)
    retry_delay_seconds: int | None = None  # for apply -> pending
    reason: str | None = None  # for conflict


def decide_ack(
    *,
    status: str,
    attempts: int,
    max_attempts: int,
    attempt: int,
    outcome: str,
    retryable: bool,
    retry_backoff_seconds: int,
) -> AckDecision:
    if attempt != attempts:
        return AckDecision("conflict", reason="The attempt does not match the command's current attempt.")

    if status == "leased":
        if outcome == "succeeded":
            return AckDecision("apply", new_status="succeeded", terminal=True)
        if retryable and attempts < max_attempts:
            return AckDecision(
                "apply", new_status="pending", retry_delay_seconds=retry_backoff_seconds * attempts
            )
        return AckDecision("apply", new_status="failed", terminal=True)

    if status == "succeeded":
        if outcome == "succeeded":
            return AckDecision("idempotent")
        return AckDecision("conflict", reason="The command already succeeded.")

    if status == "failed":
        if outcome == "failed":
            return AckDecision("idempotent")
        return AckDecision("conflict", reason="The command already failed.")

    if status == "pending":
        # A retryable failure for this very attempt was already recorded.
        if outcome == "failed" and retryable:
            return AckDecision("idempotent")
        return AckDecision("conflict", reason="The command is not leased.")

    return AckDecision("conflict", reason="The command is in an unexpected state.")
