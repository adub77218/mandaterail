"""Self-serve usage metering and Stripe Checkout/Billing hooks.

When STRIPE_SECRET_KEY is unset the module degrades to local metering and a
mock checkout session so the console stays usable without secrets.
"""

from __future__ import annotations

import json
import os
from typing import Any

from .clock import isoformat
from .db import reader, transaction
from .enforcer import usage_summary
from .ids import new_id
from .ledger import append_ledger
from .stripe_hooks import StripeHookError, verify_stripe_signature

PLANS = {
    "developer": {"name": "Developer", "price_usd": "0.00", "authorize_included": 100_000},
    "team": {"name": "Team", "price_usd": "49.00", "authorize_included": 2_000_000},
    "scale": {"name": "Scale", "price_usd": "199.00", "authorize_included": 20_000_000},
}


def stripe_secret() -> str | None:
    value = (os.environ.get("STRIPE_SECRET_KEY") or "").strip()
    return value or None


def billing_webhook_secret() -> str | None:
    value = (os.environ.get("STRIPE_BILLING_WEBHOOK_SECRET") or "").strip()
    return value or None


def metering_summary() -> dict[str, Any]:
    usage = usage_summary()
    secret_configured = stripe_secret() is not None
    return {
        "usage": usage,
        "plans": PLANS,
        "stripe_configured": secret_configured,
        "mode": "live" if secret_configured else "local_metering",
        "note": None
        if secret_configured
        else "STRIPE_SECRET_KEY is unset; checkout returns a local mock session and metering stays on this instance.",
    }


def create_checkout(plan: str, success_url: str, cancel_url: str) -> dict[str, Any]:
    if plan not in PLANS:
        raise ValueError("unknown plan")
    secret = stripe_secret()
    if not secret:
        session_id = new_id("cs_mock")
        record = {
            "id": session_id,
            "plan": plan,
            "mode": "mock",
            "url": f"{success_url}{'&' if '?' in success_url else '?'}session_id={session_id}&mock=1",
            "status": "mock_created",
        }
        with transaction() as conn:
            conn.execute(
                "INSERT INTO billing_events(id, kind, payload_json, created_at) VALUES (?, ?, ?, ?)",
                (session_id, "checkout_mock", json.dumps(record, separators=(",", ":")), isoformat()),
            )
            append_ledger(conn, "billing_checkout", record)
        return record

    import stripe

    stripe.api_key = secret
    price_env = {
        "developer": os.environ.get("STRIPE_PRICE_DEVELOPER"),
        "team": os.environ.get("STRIPE_PRICE_TEAM"),
        "scale": os.environ.get("STRIPE_PRICE_SCALE"),
    }
    price_id = (price_env.get(plan) or "").strip()
    if price_id:
        line_items = [{"price": price_id, "quantity": 1}]
        mode = "subscription"
    else:
        # One-off price_data so checkout still works when only the secret is set.
        amount_cents = {"developer": 0, "team": 4900, "scale": 19900}[plan]
        if amount_cents == 0:
            session_id = new_id("cs_free")
            return {
                "id": session_id,
                "plan": plan,
                "mode": "free",
                "url": success_url,
                "status": "free_plan",
            }
        line_items = [
            {
                "price_data": {
                    "currency": "usd",
                    "product_data": {"name": f"MandateRail {PLANS[plan]['name']}"},
                    "unit_amount": amount_cents,
                    "recurring": {"interval": "month"},
                },
                "quantity": 1,
            }
        ]
        mode = "subscription"

    session = stripe.checkout.Session.create(
        mode=mode,
        line_items=line_items,
        success_url=success_url,
        cancel_url=cancel_url,
        metadata={"plan": plan},
    )
    record = {
        "id": session.id,
        "plan": plan,
        "mode": "stripe",
        "url": session.url,
        "status": session.status,
    }
    with transaction() as conn:
        conn.execute(
            "INSERT INTO billing_events(id, kind, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (session.id, "checkout_stripe", json.dumps(record, separators=(",", ":")), isoformat()),
        )
        append_ledger(conn, "billing_checkout", {"id": session.id, "plan": plan, "mode": "stripe"})
    return record


def handle_billing_webhook(payload: bytes, signature_header: str | None) -> dict[str, Any]:
    secret = billing_webhook_secret()
    try:
        if not secret:
            raise StripeHookError(400, "STRIPE_BILLING_WEBHOOK_SECRET is unset")
        verify_stripe_signature(payload, signature_header, secret)
        event = json.loads(payload.decode("utf-8"))
    except StripeHookError:
        raise
    except Exception as exc:
        raise StripeHookError(400, f"invalid billing payload: {exc}") from exc

    event_id = str(event.get("id") or new_id("evt"))
    kind = str(event.get("type") or "unknown")
    with transaction() as conn:
        existing = conn.fetchone("SELECT id FROM billing_events WHERE id = ?", (event_id,))
        if existing:
            return {"received": True, "duplicate": True, "id": event_id}
        conn.execute(
            "INSERT INTO billing_events(id, kind, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (event_id, kind, json.dumps(event, separators=(",", ":"), default=str), isoformat()),
        )
        append_ledger(conn, "billing_webhook", {"id": event_id, "type": kind})
    return {"received": True, "duplicate": False, "id": event_id, "type": kind}


def list_billing_events(limit: int = 50) -> list[dict[str, Any]]:
    with reader() as conn:
        rows = conn.fetchall(
            "SELECT id, kind, created_at FROM billing_events ORDER BY created_at DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        )
    return [dict(r) for r in rows]
