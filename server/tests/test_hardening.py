from __future__ import annotations

from fastapi.testclient import TestClient

from mandaterail_server.db import reader
from mandaterail_server.limits import reset_limits


def _auth_body(mandate_id: str, **overrides):
    body = {
        "mandate_id": mandate_id,
        "task_id": "task_iso",
        "estimated_usd": "0.05",
        "venue": "openai:gpt-4.1",
        "args_hash": "iso-1",
    }
    body.update(overrides)
    return body


def test_security_headers_on_health(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert response.json()["badge"] == "Demo Mode"


def test_health_does_not_require_auth_and_stays_cheap(client: TestClient, monkeypatch):
    monkeypatch.setenv("CURSOR_APP_ID", "app_test_mandaterail")
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_unauthenticated_v1_and_console_return_401(client: TestClient, demo: dict, monkeypatch):
    authorize = client.post("/v1/authorize", json=_auth_body(demo["mandate_id"]))
    assert authorize.status_code == 401
    settle = client.post("/v1/settle", json={"hold_id": "hld_missing", "settled_usd": "0.01"})
    assert settle.status_code == 401
    release = client.post("/v1/release", json={"hold_id": "hld_missing"})
    assert release.status_code == 401
    mandate = client.get(f"/v1/mandates/{demo['mandate_id']}")
    assert mandate.status_code == 401
    revoke = client.post(f"/v1/mandates/{demo['mandate_id']}/revoke")
    assert revoke.status_code == 401

    monkeypatch.setenv("CURSOR_APP_ID", "app_test_mandaterail")
    monkeypatch.setenv("CURSOR_APP_IDENTITY_ISSUER", "https://identity.example.invalid")
    assert client.get("/console/bootstrap").status_code == 401
    assert client.get("/v1/ledger").status_code == 401
    assert client.get("/v1/ledger/verify").status_code == 401
    assert client.post("/console/emergency/freeze").status_code == 401


def test_api_keys_are_hashed_at_rest(client: TestClient):
    created = client.post("/console/keys", json={"name": "hash-check"}).json()
    raw = created["api_key"]
    assert raw.startswith("mr_live_")
    with reader() as conn:
        row = conn.fetchone("SELECT key_prefix, key_hash FROM api_keys WHERE id = ?", (created["id"],))
        listed = conn.fetchall("SELECT key_hash FROM api_keys")
        meta = conn.fetchone("SELECT value FROM meta WHERE key = ?", ("demo_api_key_raw",))
    assert row is not None
    assert row["key_hash"] != raw
    assert len(row["key_hash"]) == 64
    assert raw not in {item["key_hash"] for item in listed}
    assert meta is None
    listed_keys = client.get("/console/keys").json()["keys"]
    assert all("api_key" not in item for item in listed_keys)


def _second_tenant(client: TestClient) -> dict:
    key = client.post("/console/keys", json={"name": "tenant-b"}).json()
    mandate = client.post(
        "/console/mandates",
        json={
            "api_key_id": key["id"],
            "name": "tenant-b-envelope",
            "agent_id": "agent_b",
            "per_call_max_usd": "0.25",
            "per_task_max_usd": "1.00",
            "allow": ["openai:*"],
            "deny": [],
        },
    ).json()
    return {"key": key, "mandate": mandate}


def test_cross_tenant_reads_and_writes_are_forbidden(client: TestClient, demo: dict):
    other = _second_tenant(client)
    headers_a = {"Authorization": f"Bearer {demo['api_key']}"}
    headers_b = {"Authorization": f"Bearer {other['key']['api_key']}"}

    stolen_get = client.get(f"/v1/mandates/{other['mandate']['id']}", headers=headers_a)
    assert stolen_get.status_code == 403

    stolen_auth = client.post(
        "/v1/authorize",
        json=_auth_body(other["mandate"]["id"], args_hash="steal"),
        headers=headers_a,
    )
    assert stolen_auth.status_code == 403

    allowed = client.post(
        "/v1/authorize",
        json=_auth_body(other["mandate"]["id"], args_hash="owner-b"),
        headers=headers_b,
    )
    assert allowed.status_code == 200
    hold_id = allowed.json()["hold_id"]

    stolen_settle = client.post(
        "/v1/settle",
        json={"hold_id": hold_id, "settled_usd": "0.05"},
        headers=headers_a,
    )
    assert stolen_settle.status_code == 403

    stolen_release = client.post("/v1/release", json={"hold_id": hold_id}, headers=headers_a)
    assert stolen_release.status_code == 403

    stolen_revoke = client.post(f"/v1/mandates/{other['mandate']['id']}/revoke", headers=headers_a)
    assert stolen_revoke.status_code == 403

    stolen_ledger = client.get(
        "/v1/ledger",
        params={"mandate_id": other["mandate"]["id"]},
        headers=headers_a,
    )
    assert stolen_ledger.status_code == 403

    own_ledger = client.get("/v1/ledger", headers=headers_a)
    assert own_ledger.status_code == 200
    for entry in own_ledger.json()["entries"]:
        if entry.get("mandate_id"):
            mandate = client.get(f"/v1/mandates/{entry['mandate_id']}", headers=headers_a)
            assert mandate.status_code == 200


def test_request_body_over_64kb_returns_413(client: TestClient, demo: dict):
    payload = b'{"mandate_id":"' + demo["mandate_id"].encode() + b'","pad":"' + (b"a" * 70_000) + b'"}'
    response = client.post(
        "/v1/authorize",
        content=payload,
        headers={"Authorization": f"Bearer {demo['api_key']}", "Content-Type": "application/json"},
    )
    assert response.status_code == 413


def test_rate_limit_returns_429_with_retry_after(client: TestClient, monkeypatch):
    monkeypatch.setenv("MANDATERAIL_RATE_IP_PER_MIN", "3")
    reset_limits()
    statuses = [client.get("/health").status_code for _ in range(4)]
    assert statuses[:3] == [200, 200, 200]
    blocked = client.get("/health")
    assert blocked.status_code == 429
    assert blocked.headers.get("retry-after")
    assert blocked.json()["code"] == "rate_limited"


def test_api_key_callers_cannot_use_console(client: TestClient, monkeypatch):
    monkeypatch.setattr(
        "mandaterail_server.identity.verify_headers",
        lambda _headers: {"verified": True, "sub": "key:bot", "kind": "key", "simulated": False},
    )
    denied = client.get("/console/bootstrap")
    assert denied.status_code == 403
    freeze = client.post("/console/emergency/freeze")
    assert freeze.status_code == 403


def test_production_disables_demo_and_requires_admin_token(client: TestClient, monkeypatch):
    monkeypatch.setenv("MANDATERAIL_ENV", "production")
    monkeypatch.setenv("MANDATERAIL_ADMIN_TOKEN", "prod-admin-token")
    missing = client.get("/console/bootstrap")
    assert missing.status_code == 401
    wrong = client.get("/console/bootstrap", headers={"X-MandateRail-Admin": "nope"})
    assert wrong.status_code == 401
    ok = client.get("/console/bootstrap", headers={"X-MandateRail-Admin": "prod-admin-token"})
    assert ok.status_code == 200
    body = ok.json()
    assert body["env"]["badge"] == "Production Auth Enforced"
    assert body["demo"]["api_key"] == ""
    health = client.get("/health")
    assert health.json()["badge"] == "Production Auth Enforced"


def test_idempotent_replay_denies_after_freeze_and_revoke(client: TestClient, demo: dict, auth_header: dict):
    first = client.post(
        "/v1/authorize",
        json=_auth_body(demo["mandate_id"], args_hash="replay-freeze", idempotency_key="replay-1"),
        headers=auth_header,
    )
    assert first.json()["decision"] == "allow"
    client.post("/console/emergency/freeze")
    replay = client.post(
        "/v1/authorize",
        json=_auth_body(demo["mandate_id"], args_hash="replay-freeze", idempotency_key="replay-1"),
        headers=auth_header,
    )
    assert replay.json()["decision"] == "deny"
    assert replay.json()["reason"] == "emergency_freeze"
    client.post("/console/emergency/unfreeze")

    created = client.post(
        "/console/mandates",
        json={
            "api_key_id": demo["api_key_id"],
            "per_call_max_usd": "0.25",
            "per_task_max_usd": "1.00",
            "allow": ["openai:*"],
        },
    ).json()
    allowed = client.post(
        "/v1/authorize",
        json=_auth_body(created["id"], args_hash="replay-revoke", idempotency_key="replay-2"),
        headers=auth_header,
    )
    assert allowed.json()["decision"] == "allow"
    client.post(f"/v1/mandates/{created['id']}/revoke", headers=auth_header)
    revoked_replay = client.post(
        "/v1/authorize",
        json=_auth_body(created["id"], args_hash="replay-revoke", idempotency_key="replay-2"),
        headers=auth_header,
    )
    assert revoked_replay.json()["decision"] == "deny"
    assert revoked_replay.json()["reason"] == "mandate_revoked"


def test_websocket_connection_cap(client: TestClient, monkeypatch):
    monkeypatch.setenv("MANDATERAIL_WS_MAX_CONNECTIONS", "1")
    with client.websocket_connect("/ws/feed") as first:
        hello = first.receive_json()
        assert hello["type"] == "hello"
        with client.websocket_connect("/ws/feed") as second:
            try:
                second.receive_json()
                closed = False
            except Exception:
                closed = True
            assert closed or second.close_code in {1008, 1000, 1006}
