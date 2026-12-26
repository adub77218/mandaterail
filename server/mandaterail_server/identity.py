"""Require a signed-in viewer on console, ledger, billing, and live-feed routes."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, WebSocket

HELPER = Path(__file__).resolve().parent.parent.parent / "cursor" / "verify_request.mjs"


def _node() -> str:
    path = shutil.which("node")
    if not path:
        raise HTTPException(status_code=503, detail={"code": "identity_unavailable", "message": "viewer check unavailable"})
    return path


def verify_headers(headers: dict[str, str]) -> dict[str, Any]:
    if not HELPER.exists():
        raise HTTPException(status_code=503, detail={"code": "identity_unavailable", "message": "viewer check unavailable"})
    try:
        completed = subprocess.run(
            [_node(), str(HELPER)],
            input=json.dumps(headers),
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
            cwd=str(HELPER.parent),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(status_code=503, detail={"code": "identity_unavailable", "message": "viewer check failed"}) from exc
    if completed.returncode != 0:
        raise HTTPException(status_code=401, detail={"code": "unauthorized", "message": "sign-in required"})
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=401, detail={"code": "unauthorized", "message": "sign-in required"}) from exc
    if not payload.get("verified"):
        raise HTTPException(
            status_code=401,
            detail={"code": "unauthorized", "message": "sign-in required", "reason": payload.get("reason")},
        )
    return payload


def require_person(payload: dict[str, Any]) -> dict[str, Any]:
    # Console, ledger, billing, and the live feed are principal-only. Platform
    # API keys and bots verify as kind "key" and must not reset breakers, lift
    # a freeze, mint envelopes, or create spend keys.
    if payload.get("kind") != "person":
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "signed-in person required"},
        )
    return payload


def _header_map(raw: Any) -> dict[str, str]:
    return {str(k).lower(): str(v) for k, v in raw.items()}


async def require_console_viewer(request: Request) -> dict[str, Any]:
    return require_person(verify_headers(_header_map(request.headers)))


async def require_ws_viewer(ws: WebSocket) -> dict[str, Any]:
    return require_person(verify_headers(_header_map(ws.headers)))
