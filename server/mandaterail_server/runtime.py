"""Process mode and admin-token checks for demo versus production."""

from __future__ import annotations

import os

from fastapi import HTTPException, Request

from .ids import constant_time_equals

ADMIN_HEADER = "x-mandaterail-admin"


def app_env() -> str:
    value = (os.environ.get("MANDATERAIL_ENV") or "demo").strip().lower()
    return "production" if value == "production" else "demo"


def production_mode() -> bool:
    return app_env() == "production"


def admin_token() -> str:
    return (os.environ.get("MANDATERAIL_ADMIN_TOKEN") or "").strip()


def require_admin_token(request: Request) -> None:
    """Production console mutations need the admin token in addition to a signed-in person."""
    if not production_mode():
        return
    expected = admin_token()
    if not expected:
        raise HTTPException(
            status_code=503,
            detail={"code": "admin_token_unset", "message": "MANDATERAIL_ADMIN_TOKEN is required in production"},
        )
    provided = (request.headers.get(ADMIN_HEADER) or "").strip()
    if not provided or not constant_time_equals(provided, expected):
        raise HTTPException(
            status_code=401,
            detail={"code": "admin_token_required", "message": "admin token required"},
        )


def env_public() -> dict[str, str | bool]:
    mode = app_env()
    return {
        "env": mode,
        "demo": mode != "production",
        "badge": "Production Auth Enforced" if mode == "production" else "Demo Mode",
        "admin_token_required": mode == "production",
    }
