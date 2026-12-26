from __future__ import annotations

import hashlib
import hmac
import json
import time

from fastapi.testclient import TestClient

ISSUING_SECRET = "whsec_unit_issuing"
BILLING_SECRET = "whsec_unit_billing"


def sign_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    ts = int(timestamp if timestamp is not None else time.time())
    signed = f"{ts}.".encode("utf-8") + payload
    digest = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={digest}"


def _payload(amount_cents: int = 10, card_id: str = "ic_demo_card", auth_id: str = "iauth_test_1") -> bytes:
    event = {
        "id": "evt_test_issuing",
        "type": "issuing_authorization.request",
        "data": {
            "object": {
                "id": auth_id,
                "card": {"id": card_id},
                "pending_request": {"amount": amount_cents, "currency": "usd"},
                "merchant_data": {"name": "ACME CLOUD"},
                "metadata": {},
            }
        },
    }
    return json.dumps(event, separators=(",", ":")).encode("utf-8")


def test_issuing_signed_payload_approves(client: TestClient, demo: dict, monkeypatch):
    monkeypatch.setenv("STRIPE_ISSUING_WEBHOOK_SECRET", ISSUING_SECRET)
    payload = _payload(amount_cents=10)
    header = sign_payload(payload, ISSUING_SECRET)
    response = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["approved"] is True
    assert body["hold_id"]


def test_issuing_rejects_bad_hmac(client: TestClient, demo: dict, monkeypatch):
    monkeypatch.setenv("STRIPE_ISSUING_WEBHOOK_SECRET", ISSUING_SECRET)
    payload = _payload(auth_id="iauth_bad")
    header = sign_payload(payload, "whsec_wrong_secret")
    response = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["approved"] is False


def test_issuing_fail_closed_missing_signature(client: TestClient, demo: dict, monkeypatch):
    monkeypatch.setenv("STRIPE_ISSUING_WEBHOOK_SECRET", ISSUING_SECRET)
    payload = _payload(auth_id="iauth_nosig")
    response = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["approved"] is False


def test_issuing_fail_closed_when_secret_unset(client: TestClient, demo: dict):
    payload = _payload(auth_id="iauth_nosecret")
    header = sign_payload(payload, ISSUING_SECRET)
    response = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert response.json()["approved"] is False


def test_issuing_over_cap_declines(client: TestClient, demo: dict, monkeypatch):
    monkeypatch.setenv("STRIPE_ISSUING_WEBHOOK_SECRET", ISSUING_SECRET)
    payload = _payload(amount_cents=50, auth_id="iauth_over")
    header = sign_payload(payload, ISSUING_SECRET)
    response = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json()["approved"] is False
    assert response.json()["reason"] == "per_call_max_exceeded"


def test_issuing_live_secret(client: TestClient, demo: dict, monkeypatch):
    monkeypatch.setenv("STRIPE_ISSUING_WEBHOOK_SECRET", "whsec_live_unit_test")
    payload = _payload(auth_id="iauth_live")
    bad = sign_payload(payload, ISSUING_SECRET)
    denied = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Stripe-Signature": bad, "Content-Type": "application/json"},
    )
    assert denied.status_code == 400
    good = sign_payload(payload, "whsec_live_unit_test")
    ok = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Stripe-Signature": good, "Content-Type": "application/json"},
    )
    assert ok.status_code == 200
    assert ok.json()["approved"] is True


def test_issuing_stale_timestamp_rejected(client: TestClient, demo: dict, monkeypatch):
    monkeypatch.setenv("STRIPE_ISSUING_WEBHOOK_SECRET", ISSUING_SECRET)
    payload = _payload(auth_id="iauth_stale")
    header = sign_payload(payload, ISSUING_SECRET, timestamp=int(time.time()) - 10_000)
    response = client.post(
        "/v1/webhooks/stripe-issuing",
        content=payload,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )
    assert response.status_code == 400


def test_billing_degrades_without_secret(client: TestClient):
    usage = client.get("/v1/billing/usage")
    assert usage.status_code == 200
    assert usage.json()["stripe_configured"] is False
    assert usage.json()["mode"] == "local_metering"
    checkout = client.post("/v1/billing/checkout", json={"plan": "team"})
    assert checkout.status_code == 200
    assert checkout.json()["mode"] == "mock"
    assert "url" in checkout.json()


def test_billing_webhook_signed(client: TestClient, monkeypatch):
    monkeypatch.setenv("STRIPE_BILLING_WEBHOOK_SECRET", BILLING_SECRET)
    payload = json.dumps({"id": "evt_bill_1", "type": "checkout.session.completed"}).encode()
    header = sign_payload(payload, BILLING_SECRET)
    response = client.post(
        "/v1/webhooks/stripe-billing",
        content=payload,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )
    assert response.status_code == 200
    assert response.json()["received"] is True


def test_billing_webhook_fail_closed_when_secret_unset(client: TestClient):
    payload = json.dumps({"id": "evt_bill_2", "type": "checkout.session.completed"}).encode()
    header = sign_payload(payload, BILLING_SECRET)
    response = client.post(
        "/v1/webhooks/stripe-billing",
        content=payload,
        headers={"Stripe-Signature": header, "Content-Type": "application/json"},
    )
    assert response.status_code == 400
