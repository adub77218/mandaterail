"""Stripe Issuing real-time authorization. Rules-only, fail-closed, no LLM."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from typing import Any

from .enforcer import EnforceError, authorize, mandate_for_card
from .money import cents_to_nano, format_usd

SIGNATURE_TOLERANCE_SECONDS = 300


class StripeHookError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def issuing_secret() -> str | None:
    value = (os.environ.get("STRIPE_ISSUING_WEBHOOK_SECRET") or "").strip()
    return value or None


def verify_stripe_signature(payload: bytes, header: str | None, secret: str) -> None:
    """Verify Stripe-Signature HMAC-SHA256. Raises StripeHookError on failure."""
    if not header:
        raise StripeHookError(400, "missing Stripe-Signature header")
    items = {}
    for part in header.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        items.setdefault(k.strip(), []).append(v.strip())
    timestamps = items.get("t") or []
    signatures = items.get("v1") or []
    if not timestamps or not signatures:
        raise StripeHookError(400, "malformed Stripe-Signature header")
    try:
        timestamp = int(timestamps[0])
    except ValueError as exc:
        raise StripeHookError(400, "invalid Stripe-Signature timestamp") from exc
    if abs(int(time.time()) - timestamp) > SIGNATURE_TOLERANCE_SECONDS:
        raise StripeHookError(400, "Stripe-Signature timestamp outside tolerance")
    signed = f"{timestamp}.".encode("utf-8") + payload
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise StripeHookError(400, "Stripe-Signature verification failed")


def sign_test_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    if not secret:
        raise StripeHookError(400, "webhook secret required")
    ts = int(timestamp if timestamp is not None else time.time())
    signed = f"{ts}.".encode("utf-8") + payload
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def _extract_authorization(event: dict[str, Any]) -> dict[str, Any]:
    obj = event.get("data", {}).get("object") if isinstance(event.get("data"), dict) else None
    if not isinstance(obj, dict):
        # Allow a compact test payload that is the authorization object itself.
        if "pending_request" in event or "amount" in event:
            obj = event
        else:
            raise StripeHookError(400, "authorization object missing")
    return obj


def handle_issuing_webhook(payload: bytes, signature_header: str | None) -> dict[str, Any]:
    """Evaluate a Stripe Issuing authorization request. Fail closed on any error."""
    secret = issuing_secret()
    try:
        if not secret:
            raise StripeHookError(400, "STRIPE_ISSUING_WEBHOOK_SECRET is unset")
        verify_stripe_signature(payload, signature_header, secret)
        event = json.loads(payload.decode("utf-8"))
        if not isinstance(event, dict):
            raise StripeHookError(400, "payload must be a JSON object")
    except StripeHookError:
        raise
    except Exception as exc:
        raise StripeHookError(400, f"invalid webhook payload: {exc}") from exc

    try:
        auth = _extract_authorization(event)
        card = auth.get("card")
        if isinstance(card, dict):
            card_id = str(card.get("id") or "")
        else:
            card_id = str(card or auth.get("card_id") or "")
        if not card_id:
            return {"approved": False, "reason": "card_missing"}

        pending = auth.get("pending_request") if isinstance(auth.get("pending_request"), dict) else {}
        amount_cents = pending.get("amount", auth.get("amount"))
        if isinstance(amount_cents, bool) or isinstance(amount_cents, float):
            return {"approved": False, "reason": "invalid_amount"}
        if not isinstance(amount_cents, int):
            try:
                amount_cents = int(str(amount_cents))
            except Exception:
                return {"approved": False, "reason": "invalid_amount"}
        estimated_nano = cents_to_nano(amount_cents)
        estimated_usd = format_usd(estimated_nano)

        mandate = mandate_for_card(card_id)
        if mandate is None:
            # Demo fallback: metadata.mandate_id
            metadata = auth.get("metadata") if isinstance(auth.get("metadata"), dict) else {}
            mandate_id = str(metadata.get("mandate_id") or "")
            api_key_id = None
            if mandate_id:
                from .db import reader

                with reader() as conn:
                    row = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,))
                    mandate = dict(row) if row else None
            if mandate is None:
                return {"approved": False, "reason": "card_unbound"}
        api_key_id = mandate["api_key_id"]
        mandate_id = mandate["id"]
        auth_id = str(auth.get("id") or event.get("id") or "iauth_unknown")
        merchant = ""
        merchant_data = auth.get("merchant_data")
        if isinstance(merchant_data, dict):
            merchant = str(merchant_data.get("name") or merchant_data.get("network_id") or "")
        args_hash = hashlib.sha256(
            f"card:issuing|{card_id}|{merchant}|{amount_cents}|{auth_id}".encode("utf-8")
        ).hexdigest()

        result = authorize(
            api_key_id=api_key_id,
            mandate_id=mandate_id,
            task_id=f"stripe:{auth_id}",
            estimated_usd=estimated_usd,
            venue="card:issuing",
            args_hash=args_hash,
            idempotency_key=f"stripe:{auth_id}",
            tool="stripe.issuing",
        )
        approved = result.get("decision") == "allow"
        response = {
            "approved": approved,
            "reason": result.get("reason"),
            "hold_id": result.get("hold_id"),
            "mandate_id": mandate_id,
        }
        # If approved, settle immediately for issuing auth (amount is known).
        if approved and result.get("hold_id"):
            from .enforcer import settle

            try:
                settle(api_key_id=api_key_id, hold_id=result["hold_id"], settled_usd=estimated_usd)
            except EnforceError:
                # Reservation stands; capture can settle later. Still approve the auth
                # because the hold already reserved budget atomically.
                pass
        return response
    except StripeHookError:
        raise
    except Exception:
        # Fail closed: never approve on unexpected errors.
        return {"approved": False, "reason": "enforcer_error"}
