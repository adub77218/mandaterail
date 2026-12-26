"""MandateRail FastAPI application: enforcer, console API, Stripe hooks, live feed."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import Any

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import billing, stripe_hooks
from .auth import extract_bearer, require_api_key
from .clock import isoformat
from .db import init_db, reader
from .limits import GuardMiddleware, ws_limit
from .enforcer import (
    EnforceError,
    authorize,
    bind_card,
    create_api_key,
    create_mandate,
    ensure_demo_workspace,
    freeze_status,
    get_mandate,
    list_api_keys,
    list_mandates,
    lookup_api_key,
    recent_holds,
    release,
    reset_mandate,
    revoke_api_key,
    revoke_mandate,
    set_freeze,
    settle,
    usage_summary,
)
from .feed import hub
from .identity import require_console_viewer, require_ws_viewer
from .ledger import list_ledger, verify_chain
from .money import MoneyError, parse_usd
from .runtime import env_public, production_mode, require_admin_token

CONSOLE_DIST = Path(__file__).resolve().parent.parent.parent / "console" / "dist"

app = FastAPI(
    title="MandateRail",
    version="0.1.0",
    description="Atomic spend-enforcer and circuit-breaker rail for autonomous agents.",
)

# Same-origin console is the production path. Vite dev proxies /v1 and /ws.
# Restrict CORS to local console origins rather than a wildcard.
_cors_origins = [
    origin.strip()
    for origin in (os.environ.get("MANDATERAIL_CORS_ORIGINS") or "http://127.0.0.1:5173,http://localhost:5173").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-Api-Key", "Stripe-Signature", "X-MandateRail-Admin"],
)
app.add_middleware(GuardMiddleware)


@app.exception_handler(EnforceError)
async def enforce_error_handler(_request: Request, exc: EnforceError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": exc.message})


@app.exception_handler(MoneyError)
async def money_error_handler(_request: Request, exc: MoneyError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"code": "invalid_amount", "message": str(exc)})


@app.exception_handler(stripe_hooks.StripeHookError)
async def stripe_error_handler(_request: Request, exc: stripe_hooks.StripeHookError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"approved": False, "reason": exc.message})


class AuthorizeBody(BaseModel):
    mandate_id: str
    task_id: str
    estimated_usd: str
    venue: str
    args_hash: str
    idempotency_key: str | None = None
    open_ended: bool = False
    tool: str | None = None


class SettleBody(BaseModel):
    hold_id: str
    settled_usd: str


class ReleaseBody(BaseModel):
    hold_id: str
    reason: str = "released"


class CreateKeyBody(BaseModel):
    name: str = "default"


class CreateMandateBody(BaseModel):
    api_key_id: str
    name: str | None = None
    agent_id: str = "agent_default"
    per_call_max_usd: str
    per_task_max_usd: str
    max_calls_per_task: int = Field(default=50, ge=1, le=10_000)
    max_calls_per_minute: int = Field(default=30, ge=1, le=100_000)
    duplicate_window_seconds: int = Field(default=20, ge=1, le=3600)
    windows: list[dict[str, Any]] | None = None
    allow: list[str] | None = None
    deny: list[str] | None = None
    expires_at: str | None = None
    allow_open_ended: bool = False


class BindCardBody(BaseModel):
    card_id: str
    mandate_id: str


class CheckoutBody(BaseModel):
    plan: str = "developer"
    success_url: str = "http://127.0.0.1:8787/?checkout=success"
    cancel_url: str = "http://127.0.0.1:8787/?checkout=cancel"


class StressBody(BaseModel):
    kind: str = Field(pattern="^(runaway|race)$")


@app.on_event("startup")
async def on_startup() -> None:
    init_db()
    hub.bind_loop(asyncio.get_running_loop())
    if not production_mode():
        ensure_demo_workspace()


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "service": "mandaterail", "ts": isoformat(), **env_public()}


async def require_console_admin(request: Request, viewer: dict = Depends(require_console_viewer)) -> dict[str, Any]:
    require_admin_token(request)
    return viewer


async def ledger_reader(request: Request) -> dict[str, Any]:
    """Console people see the workspace ledger. API keys see only their own mandates."""
    raw = extract_bearer(request.headers.get("authorization"), request.headers.get("x-api-key"))
    if raw:
        row = lookup_api_key(raw)
        if row is None:
            raise HTTPException(status_code=401, detail={"code": "invalid_api_key", "message": "API key is invalid or revoked"})
        return {"kind": "key", "api_key_id": row["id"]}
    viewer = await require_console_viewer(request)
    require_admin_token(request)
    return {"kind": "person", "viewer": viewer}


def _require_usd_string(payload: dict[str, Any], field: str) -> str:
    if field not in payload:
        raise HTTPException(status_code=400, detail={"code": "invalid_amount", "message": f"{field} is required"})
    value = payload[field]
    if not isinstance(value, str):
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_amount", "message": "IEEE floats are forbidden; pass a decimal string"},
        )
    parse_usd(value)
    return value


@app.post("/v1/authorize")
async def v1_authorize(request: Request, api_key: dict = Depends(require_api_key)) -> dict[str, Any]:
    started = time.perf_counter()
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail={"code": "invalid_request", "message": "JSON object required"})
    estimated = _require_usd_string(payload, "estimated_usd")
    body = AuthorizeBody.model_validate({**payload, "estimated_usd": estimated})
    result = authorize(
        api_key_id=api_key["id"],
        mandate_id=body.mandate_id,
        task_id=body.task_id,
        estimated_usd=body.estimated_usd,
        venue=body.venue,
        args_hash=body.args_hash,
        idempotency_key=body.idempotency_key,
        open_ended=body.open_ended,
        tool=body.tool,
    )
    result["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return result


@app.post("/v1/settle")
async def v1_settle(request: Request, api_key: dict = Depends(require_api_key)) -> dict[str, Any]:
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail={"code": "invalid_request", "message": "JSON object required"})
    settled = _require_usd_string(payload, "settled_usd")
    body = SettleBody.model_validate({**payload, "settled_usd": settled})
    return settle(api_key_id=api_key["id"], hold_id=body.hold_id, settled_usd=body.settled_usd)


@app.post("/v1/release")
def v1_release(body: ReleaseBody, api_key: dict = Depends(require_api_key)) -> dict[str, Any]:
    return release(api_key_id=api_key["id"], hold_id=body.hold_id, reason=body.reason)


@app.get("/v1/mandates/{mandate_id}")
def v1_get_mandate(mandate_id: str, api_key: dict = Depends(require_api_key)) -> dict[str, Any]:
    mandate = get_mandate(mandate_id)
    if mandate["api_key_id"] != api_key["id"]:
        raise HTTPException(status_code=403, detail={"code": "mandate_forbidden"})
    return mandate


@app.post("/v1/mandates/{mandate_id}/revoke")
def v1_revoke_mandate(mandate_id: str, api_key: dict = Depends(require_api_key)) -> dict[str, Any]:
    # Agent keys may revoke their own mandate (kill switch from SDK). Console can also revoke.
    mandate = get_mandate(mandate_id)
    if mandate["api_key_id"] != api_key["id"]:
        raise HTTPException(status_code=403, detail={"code": "mandate_forbidden"})
    return revoke_mandate(mandate_id, reason="api_revoke")


@app.get("/v1/ledger/verify")
def v1_ledger_verify(principal: dict = Depends(ledger_reader)) -> dict[str, Any]:
    # Chain integrity is a hash walk, not a tenant payload dump.
    with reader() as conn:
        result = verify_chain(conn)
    if principal["kind"] == "key":
        return {"ok": result["ok"], "reason": result["reason"], "broken_at": result.get("broken_at")}
    return result


@app.get("/v1/ledger")
def v1_ledger(
    limit: int = 100,
    mandate_id: str | None = None,
    principal: dict = Depends(ledger_reader),
) -> dict[str, Any]:
    api_key_id = principal.get("api_key_id") if principal["kind"] == "key" else None
    if api_key_id and mandate_id:
        mandate = get_mandate(mandate_id)
        if mandate["api_key_id"] != api_key_id:
            raise HTTPException(status_code=403, detail={"code": "mandate_forbidden"})
    with reader() as conn:
        return {"entries": list_ledger(conn, limit=limit, mandate_id=mandate_id, api_key_id=api_key_id)}


@app.post("/v1/webhooks/stripe-issuing")
async def stripe_issuing_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
) -> dict[str, Any]:
    payload = await request.body()
    if len(payload) > 64_000:
        return {"approved": False, "reason": "payload_too_large"}
    try:
        return stripe_hooks.handle_issuing_webhook(payload, stripe_signature)
    except stripe_hooks.StripeHookError as exc:
        return JSONResponse(status_code=exc.status, content={"approved": False, "reason": exc.message})


@app.post("/v1/webhooks/stripe-billing")
async def stripe_billing_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
) -> dict[str, Any]:
    payload = await request.body()
    if len(payload) > 64_000:
        raise HTTPException(status_code=413, detail={"code": "payload_too_large", "message": "request body exceeds 64 KB"})
    try:
        return billing.handle_billing_webhook(payload, stripe_signature)
    except stripe_hooks.StripeHookError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.message) from exc


@app.get("/v1/billing/usage")
def billing_usage(_viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return billing.metering_summary()


@app.post("/v1/billing/checkout")
def billing_checkout(body: CheckoutBody, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    try:
        return billing.create_checkout(body.plan, body.success_url, body.cancel_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --- Console (self-serve developer cloud) ---------------------------------


@app.get("/console/bootstrap")
def console_bootstrap(_viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    demo = ensure_demo_workspace() if not production_mode() else {
        "api_key_id": "",
        "api_key": "",
        "mandate_id": "",
        "prefix": "",
    }
    status = freeze_status()
    return {
        "demo": demo,
        "env": env_public(),
        "freeze": status,
        "mandates": list_mandates(),
        "keys": list_api_keys(),
        "usage": usage_summary(),
        "holds": recent_holds(40),
    }


@app.post("/console/keys")
def console_create_key(body: CreateKeyBody, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return create_api_key(body.name)


@app.get("/console/keys")
def console_list_keys(_viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return {"keys": list_api_keys()}


@app.post("/console/keys/{key_id}/revoke")
def console_revoke_key(key_id: str, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return revoke_api_key(key_id)


@app.post("/console/mandates")
def console_create_mandate(body: CreateMandateBody, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    payload = body.model_dump()
    api_key_id = payload.pop("api_key_id")
    return create_mandate(api_key_id, payload)


@app.get("/console/mandates")
def console_list_mandates(_viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return {"mandates": list_mandates()}


@app.post("/console/mandates/{mandate_id}/revoke")
def console_revoke_mandate(mandate_id: str, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return revoke_mandate(mandate_id, reason="console_kill_switch")


@app.post("/console/mandates/{mandate_id}/reset")
def console_reset_mandate(mandate_id: str, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return reset_mandate(mandate_id)


@app.post("/console/emergency/freeze")
def console_freeze(_viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return set_freeze(True)


@app.post("/console/emergency/unfreeze")
def console_unfreeze(_viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return set_freeze(False)


@app.get("/console/state")
def console_state(_viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return {
        "freeze": freeze_status(),
        "mandates": list_mandates(),
        "keys": list_api_keys(),
        "usage": usage_summary(),
        "holds": recent_holds(40),
    }


@app.post("/console/cards/bind")
def console_bind_card(body: BindCardBody, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    return bind_card(body.card_id, body.mandate_id)


@app.post("/console/stress")
def console_stress(body: StressBody, _viewer: dict = Depends(require_console_admin)) -> dict[str, Any]:
    """Live API stress tests. Creates a dedicated envelope and calls authorize() for real."""
    demo = ensure_demo_workspace()
    api_key_id = demo["api_key_id"]
    if body.kind == "runaway":
        mandate = create_mandate(
            api_key_id,
            {
                "name": "Stress: 3 AM runaway loop",
                "agent_id": "agent_runaway",
                "per_call_max_usd": "0.10",
                "per_task_max_usd": "5.00",
                "max_calls_per_task": 50,
                "max_calls_per_minute": 60,
                "duplicate_window_seconds": 30,
                "windows": [
                    {"name": "hourly", "duration_seconds": 3600, "max_usd": "5.00"},
                    {"name": "daily", "duration_seconds": 86400, "max_usd": "20.00"},
                ],
                "allow": ["stress:*", "openai:*"],
                "deny": [],
            },
        )
        results = []
        args_hash = "runaway-identical-tool-args"
        for i in range(6):
            result = authorize(
                api_key_id=api_key_id,
                mandate_id=mandate["id"],
                task_id="task_runaway",
                estimated_usd="0.05",
                venue="stress:loop",
                args_hash=args_hash,
                tool="stress.runaway",
            )
            if result["decision"] == "allow" and result.get("hold_id"):
                settle(api_key_id=api_key_id, hold_id=result["hold_id"], settled_usd="0.05")
            results.append(result)
        return {
            "kind": "runaway",
            "live": True,
            "mandate_id": mandate["id"],
            "label": "LIVE API TEST — 3 AM Runaway Agent Loop",
            "results": results,
            "mandate": get_mandate(mandate["id"]),
        }

    # 20 concurrent race-condition calls against a $1.00 task cap at $0.10 each.
    mandate = create_mandate(
        api_key_id,
        {
            "name": "Stress: 20 concurrent race",
            "agent_id": "agent_race",
            "per_call_max_usd": "0.10",
            "per_task_max_usd": "1.00",
            "max_calls_per_task": 50,
            "max_calls_per_minute": 60,
            "duplicate_window_seconds": 30,
            "windows": [
                {"name": "hourly", "duration_seconds": 3600, "max_usd": "5.00"},
                {"name": "daily", "duration_seconds": 86400, "max_usd": "20.00"},
            ],
            "allow": ["stress:*"],
            "deny": [],
        },
    )
    import concurrent.futures

    def one(i: int) -> dict[str, Any]:
        return authorize(
            api_key_id=api_key_id,
            mandate_id=mandate["id"],
            task_id="task_race",
            estimated_usd="0.10",
            venue="stress:race",
            args_hash=f"race-call-{i}",
            tool="stress.race",
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(one, range(20)))
    allowed = [r for r in results if r["decision"] == "allow"]
    denied = [r for r in results if r["decision"] == "deny"]
    reserved = sum(parse_usd(r.get("estimated_usd") or "0.10") for r in allowed)
    return {
        "kind": "race",
        "live": True,
        "mandate_id": mandate["id"],
        "label": "LIVE API TEST — 20 Concurrent Race-Condition Calls",
        "allowed": len(allowed),
        "denied": len(denied),
        "reserved_usd": __import__("mandaterail_server.money", fromlist=["format_usd"]).format_usd(reserved),
        "task_cap_usd": "1.00",
        "results": results,
        "mandate": get_mandate(mandate["id"]),
    }


@app.websocket("/ws/feed")
async def ws_feed(ws: WebSocket) -> None:
    try:
        await require_ws_viewer(ws)
    except HTTPException as exc:
        await ws.close(code=4401 if exc.status_code == 401 else 4403)
        return
    accepted = await hub.connect(ws, ws_limit())
    if not accepted:
        try:
            await ws.close(code=1008)
        except Exception:
            pass
        return
    try:
        await ws.send_json({"type": "hello", "ts": isoformat(), "ledger": freeze_status()["ledger"]})
        while True:
            message = await ws.receive_text()
            if len(message) > 4096:
                await ws.close(code=1009)
                break
    except WebSocketDisconnect:
        await hub.disconnect(ws)
    except Exception:
        await hub.disconnect(ws)


def _console_index() -> Path | None:
    index = CONSOLE_DIST / "index.html"
    return index if index.exists() else None


if CONSOLE_DIST.exists():
    assets = CONSOLE_DIST / "assets"
    if assets.exists():
        app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")


@app.get("/")
def spa_root() -> Any:
    index = _console_index()
    if index:
        return FileResponse(index)
    return {
        "service": "MandateRail",
        "console": "build console/ (npm run build) to serve the developer UI",
        "docs": "/docs",
    }


@app.get("/{full_path:path}")
def spa_fallback(full_path: str) -> Any:
    # Do not swallow API routes; FastAPI matches those first. Serve SPA assets or index.
    if full_path.startswith(("v1/", "console/", "ws/", "health", "docs", "openapi", "redoc")):
        raise HTTPException(status_code=404, detail="not found")
    candidate = (CONSOLE_DIST / full_path).resolve()
    dist_root = CONSOLE_DIST.resolve()
    if candidate.exists() and candidate.is_file() and (candidate == dist_root or dist_root in candidate.parents):
        return FileResponse(candidate)
    index = _console_index()
    if index:
        return FileResponse(index)
    raise HTTPException(status_code=404, detail="not found")
