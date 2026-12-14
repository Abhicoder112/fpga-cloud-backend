from app.core.command_state import decide_ack


def decide(status, attempts, attempt, outcome, retryable=False, max_attempts=3, backoff=15):
    return decide_ack(status=status, attempts=attempts, max_attempts=max_attempts, attempt=attempt,
                      outcome=outcome, retryable=retryable, retry_backoff_seconds=backoff)


def test_leased_success_finishes_the_command():
    d = decide("leased", 1, 1, "succeeded")
    assert (d.action, d.new_status, d.terminal) == ("apply", "succeeded", True)


def test_leased_failure_without_retry_is_terminal():
    d = decide("leased", 1, 1, "failed")
    assert (d.action, d.new_status, d.terminal, d.retry_delay_seconds) == ("apply", "failed", True, None)


def test_retryable_failure_requeues_with_linear_backoff_while_attempts_remain():
    assert decide("leased", 1, 1, "failed", True).retry_delay_seconds == 15
    d = decide("leased", 2, 2, "failed", True)
    assert (d.new_status, d.terminal, d.retry_delay_seconds) == ("pending", False, 30)


def test_retryable_failure_on_the_last_attempt_is_terminal():
    d = decide("leased", 3, 3, "failed", True)
    assert (d.action, d.new_status, d.terminal) == ("apply", "failed", True)


def test_wrong_or_stale_attempt_is_always_a_conflict():
    for status in ("pending", "leased", "succeeded", "failed"):
        for attempt in (1, 3):
            assert decide(status, 2, attempt, "succeeded").action == "conflict", (status, attempt)
    assert decide("pending", 0, 1, "failed", True).action == "conflict"  # never leased


def test_repeating_the_same_ack_is_idempotent():
    assert decide("succeeded", 1, 1, "succeeded").action == "idempotent"
    assert decide("failed", 1, 1, "failed").action == "idempotent"
    assert decide("failed", 3, 3, "failed", True).action == "idempotent"
    assert decide("pending", 1, 1, "failed", True).action == "idempotent"  # retry already scheduled


def test_a_different_outcome_for_a_finished_command_is_a_conflict():
    assert decide("succeeded", 1, 1, "failed").action == "conflict"
    assert decide("failed", 1, 1, "succeeded").action == "conflict"
    assert decide("pending", 1, 1, "succeeded").action == "conflict"
    assert decide("pending", 1, 1, "failed", False).action == "conflict"


def test_zero_backoff_is_allowed():
    assert decide("leased", 1, 1, "failed", True, backoff=0).retry_delay_seconds == 0
