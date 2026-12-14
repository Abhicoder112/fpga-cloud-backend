from datetime import datetime, timedelta, timezone

from app.core.device_status import compute_status, seconds_since

NOW = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)


def test_never_seen_is_unknown():
    assert compute_status(None, NOW) == "unknown"
    assert seconds_since(None, NOW) is None


def test_online_up_to_and_including_90_seconds():
    for seconds in (0, 1, 30, 89, 90):
        assert compute_status(NOW - timedelta(seconds=seconds), NOW) == "online", seconds


def test_offline_after_90_seconds():
    for seconds in (91, 120, 3600, 86_400 * 30):
        assert compute_status(NOW - timedelta(seconds=seconds), NOW) == "offline", seconds


def test_fractional_seconds_are_floored():
    assert seconds_since(NOW - timedelta(seconds=90, milliseconds=900), NOW) == 90
    assert compute_status(NOW - timedelta(seconds=90, milliseconds=900), NOW) == "online"


def test_future_timestamps_do_not_go_negative():
    assert seconds_since(NOW + timedelta(seconds=5), NOW) == 0
    assert compute_status(NOW + timedelta(seconds=5), NOW) == "online"
