"""Text validation shared by request schemas. Standard library only.

Control characters are rejected because they are never legitimate in names or notes and
cause trouble in logs, terminals and CSV exports. Lone surrogates (category Cs) cannot be
encoded as UTF-8 and would otherwise fail at the database as a 500. NUL (a control
character) is rejected for the same reason. Zero-width joiners and similar format
characters (category Cf) are allowed so that emoji sequences keep working.
"""

from __future__ import annotations

import unicodedata

_WHITESPACE_CONTROLS = frozenset({"\n", "\r", "\t"})


def has_forbidden_characters(value: str, *, allow_whitespace_controls: bool = False) -> bool:
    for char in value:
        category = unicodedata.category(char)
        if category == "Cs":
            return True
        if category == "Cc" and not (allow_whitespace_controls and char in _WHITESPACE_CONTROLS):
            return True
    return False


def json_object_problem(value: object, *, max_bytes: int = 4096) -> str | None:
    """Why `value` cannot be stored as a jsonb object, or None if it can. Standard library only.

    PostgreSQL's jsonb rejects NUL characters and lone surrogates (they would surface as a 500),
    and objects are size-capped so a device cannot grow a row without bound.
    """
    import json

    if not isinstance(value, dict):
        return "must be a JSON object"
    try:
        compact = json.dumps(value, separators=(",", ":"), ensure_ascii=True)
        raw = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, UnicodeEncodeError):
        return "contains values that cannot be stored (invalid text or non-JSON types)"
    if "\\u0000" in compact:
        return "must not contain NUL characters"
    if len(raw) > max_bytes:
        return f"must be at most {max_bytes} bytes when serialised"
    return None
