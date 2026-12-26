"""Opaque identifier helpers."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def new_api_key() -> tuple[str, str, str]:
    """Return (raw_key, prefix, sha256_hash). Raw key is shown once."""
    raw = "mr_live_" + secrets.token_urlsafe(32)
    prefix = raw[:16]
    return raw, prefix, hash_secret(raw)


def hash_secret(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
