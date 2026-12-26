"""API key extraction for agent-facing /v1 routes."""

from __future__ import annotations

from fastapi import Header, HTTPException, Request

from .enforcer import lookup_api_key


def extract_bearer(authorization: str | None, x_api_key: str | None) -> str | None:
    if x_api_key:
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


async def require_api_key(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-Api-Key"),
) -> dict:
    raw = extract_bearer(authorization, x_api_key)
    if not raw:
        raise HTTPException(status_code=401, detail={"code": "missing_api_key", "message": "API key required"})
    row = lookup_api_key(raw)
    if row is None:
        raise HTTPException(status_code=401, detail={"code": "invalid_api_key", "message": "API key is invalid or revoked"})
    request.state.api_key = row
    return row
