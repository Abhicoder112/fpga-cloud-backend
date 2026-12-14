"""Online/offline rules from the master brief (section 5). Standard library only.

Online: last heartbeat within 90 seconds. Offline: older. Unknown: never connected.
Both timestamps must come from the database clock (never the device's clock).
"""

from __future__ import annotations

from datetime import datetime

from app.constants import ONLINE_THRESHOLD_SECONDS


def seconds_since(last_seen: datetime | None, now: datetime) -> int | None:
    if last_seen is None:
        return None
    return max(0, int((now - last_seen).total_seconds()))


def compute_status(last_seen: datetime | None, now: datetime) -> str:
    elapsed = seconds_since(last_seen, now)
    if elapsed is None:
        return "unknown"
    return "online" if elapsed <= ONLINE_THRESHOLD_SECONDS else "offline"
