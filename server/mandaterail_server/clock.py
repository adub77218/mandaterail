"""UTC timestamps as RFC3339 strings with millisecond precision."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def isoformat(dt: datetime | None = None) -> str:
    value = dt or utcnow()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso(value: str) -> datetime:
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def plus_seconds(seconds: int, dt: datetime | None = None) -> str:
    return isoformat((dt or utcnow()) + timedelta(seconds=seconds))


def minus_seconds(seconds: int, dt: datetime | None = None) -> str:
    return isoformat((dt or utcnow()) - timedelta(seconds=seconds))


def day_key(dt: datetime | None = None) -> str:
    return (dt or utcnow()).strftime("%Y-%m-%d")
