"""Device credential helpers. Standard library only.

Design (documentation/api/endpoint-schemas.md section 6.3):
- A credential is 'dc_' + 43 URL-safe characters (256 random bits).
- Only its SHA-256 hex digest is stored. The raw value is shown to the user once.
- Verification hashes the presented value, looks the hash up, then requires that the
  resolved device's public ID equals the ID in the request (constant-time compare).

An unsalted SHA-256 is appropriate here because the input is a uniformly random
256-bit secret, not a human-chosen password; there is nothing to brute-force or
rainbow-table.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import uuid

DEVICE_CREDENTIAL_PREFIX = "dc_"
SCHEME = "Device"

_CREDENTIAL_RE = re.compile(r"dc_[A-Za-z0-9_-]{43}")
_HASH_RE = re.compile(r"[0-9a-f]{64}")
_AUTH_HEADER_RE = re.compile(r"Device[ \t]+(\S+)", re.IGNORECASE)
_MAX_HEADER_LENGTH = 200


def generate_device_credential() -> str:
    return DEVICE_CREDENTIAL_PREFIX + secrets.token_urlsafe(32)


def hash_device_credential(credential: str) -> str:
    return hashlib.sha256(credential.encode("utf-8")).hexdigest()


def is_well_formed_credential(value: str | None) -> bool:
    return bool(value) and _CREDENTIAL_RE.fullmatch(value) is not None


def extract_device_credential(authorization_header: str | None) -> str | None:
    """Return the credential from 'Authorization: Device <credential>', or None.

    Anything malformed yields None so callers answer with one generic 401 and never
    hit the database for obviously bad input.
    """
    if not authorization_header or len(authorization_header) > _MAX_HEADER_LENGTH:
        return None
    match = _AUTH_HEADER_RE.fullmatch(authorization_header.strip())
    if match is None:
        return None
    credential = match.group(1)
    return credential if is_well_formed_credential(credential) else None


def hashes_equal(left: str, right: str) -> bool:
    if _HASH_RE.fullmatch(left) is None or _HASH_RE.fullmatch(right) is None:
        return False
    return hmac.compare_digest(left.encode("ascii"), right.encode("ascii"))


def public_ids_equal(left: str, right: str) -> bool:
    return hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def new_request_id() -> str:
    return str(uuid.uuid4())
