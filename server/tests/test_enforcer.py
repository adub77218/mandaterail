from __future__ import annotations

import concurrent.futures
import hashlib

from fastapi.testclient import TestClient

from mandaterail_server.enforcer import authorize, create_mandate, settle
from mandaterail_server.money import parse_usd


def _auth(client: TestClient, key: str, mandate_id: str, **overrides):
    body = {
        "mandate_id": mandate_id,
        "task_id": "task_1",
        "estimated_usd": "0.10",
        "venue": "openai:gpt-4.1",
        "args_hash": "abc123",
    }
    body.update(overrides)
    return client.post("/v1/authorize", json=body, headers={"Authorization": f"Bearer {key}"})


def test_authorize_allow_and_settle(client: TestClient, demo: dict, auth_header: dict):
    response = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="unique-1")
    assert response.status_code == 200
    data = response.json()
    assert data["decision"] == "allow"
    assert data["hold_id"]
    assert data["remaining"]["per_task_pending_usd"] == "0.1"
    settle_resp = client.post(
        "/v1/settle",
        json={"hold_id": data["hold_id"], "settled_usd": "0.08"},
        headers=auth_header,
    )
    assert settle_resp.status_code == 200
    settled = settle_resp.json()
    assert settled["decision"] == "settled"
    assert settled["remaining"]["per_task_spent_usd"] == "0.08"
    assert settled["remaining"]["per_task_pending_usd"] == "0"


def test_reject_float_amount(client: TestClient, demo: dict):
    response = client.post(
        "/v1/authorize",
        json={
            "mandate_id": demo["mandate_id"],
            "task_id": "task_1",
            "estimated_usd": 0.10,
            "venue": "openai:gpt-4.1",
            "args_hash": "x",
        },
        headers={"Authorization": f"Bearer {demo['api_key']}"},
    )
    assert response.status_code == 400
    assert "decimal string" in response.json()["detail"]["message"]


def test_per_call_and_venue_deny(client: TestClient, demo: dict):
    over = _auth(client, demo["api_key"], demo["mandate_id"], estimated_usd="0.50", args_hash="over")
    assert over.json()["decision"] == "deny"
    assert over.json()["reason"] == "per_call_max_exceeded"

    denied_venue = _auth(
        client,
        demo["api_key"],
        demo["mandate_id"],
        venue="openai:gpt-4-unrestricted",
        args_hash="deny-venue",
    )
    assert denied_venue.json()["decision"] == "deny"
    assert denied_venue.json()["reason"].startswith("venue_denied")

    unknown = _auth(
        client,
        demo["api_key"],
        demo["mandate_id"],
        venue="cohere:command",
        args_hash="unknown-venue",
    )
    assert unknown.json()["decision"] == "deny"
    assert unknown.json()["reason"] == "venue_not_allowlisted"


def test_release_frees_pending(client: TestClient, demo: dict, auth_header: dict):
    allowed = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="rel-1").json()
    assert allowed["decision"] == "allow"
    released = client.post("/v1/release", json={"hold_id": allowed["hold_id"]}, headers=auth_header)
    assert released.status_code == 200
    assert released.json()["decision"] == "released"
    assert released.json()["remaining"]["per_task_pending_usd"] == "0"


def test_rolling_window_cap(client: TestClient, demo: dict):
    created = client.post(
        "/console/mandates",
        json={
            "api_key_id": demo["api_key_id"],
            "name": "hourly-tight",
            "agent_id": "agent_window",
            "per_call_max_usd": "0.40",
            "per_task_max_usd": "10.00",
            "max_calls_per_task": 50,
            "max_calls_per_minute": 60,
            "windows": [{"name": "hourly", "duration_seconds": 3600, "max_usd": "0.50"}],
            "allow": ["openai:*"],
            "deny": [],
        },
    )
    assert created.status_code == 200
    mandate_id = created.json()["id"]
    first = _auth(client, demo["api_key"], mandate_id, estimated_usd="0.40", args_hash="w1", task_id="tw")
    assert first.json()["decision"] == "allow"
    client.post(
        "/v1/settle",
        json={"hold_id": first.json()["hold_id"], "settled_usd": "0.40"},
        headers={"Authorization": f"Bearer {demo['api_key']}"},
    )
    second = _auth(client, demo["api_key"], mandate_id, estimated_usd="0.20", args_hash="w2", task_id="tw")
    assert second.json()["decision"] == "deny"
    assert second.json()["reason"] == "window_exceeded:hourly"


def test_two_strike_loop_breaker(client: TestClient, demo: dict):
    created = client.post(
        "/console/mandates",
        json={
            "api_key_id": demo["api_key_id"],
            "name": "loop",
            "agent_id": "agent_loop",
            "per_call_max_usd": "0.10",
            "per_task_max_usd": "5.00",
            "max_calls_per_task": 50,
            "max_calls_per_minute": 60,
            "duplicate_window_seconds": 30,
            "windows": [{"name": "hourly", "duration_seconds": 3600, "max_usd": "5.00"}],
            "allow": ["openai:*"],
            "deny": [],
        },
    )
    mandate_id = created.json()["id"]
    args = hashlib.sha256(b"same-tool-args").hexdigest()
    decisions = []
    for i in range(4):
        resp = _auth(
            client,
            demo["api_key"],
            mandate_id,
            args_hash=args,
            task_id="loop_task",
            idempotency_key=f"loop-{i}",
        )
        decisions.append(resp.json())
        if resp.json()["decision"] == "allow":
            client.post(
                "/v1/settle",
                json={"hold_id": resp.json()["hold_id"], "settled_usd": "0.10"},
                headers={"Authorization": f"Bearer {demo['api_key']}"},
            )
    assert decisions[0]["decision"] == "allow"  # original
    assert decisions[1]["decision"] == "allow"  # first strike
    assert decisions[2]["decision"] == "deny"
    assert decisions[2]["reason"] == "duplicate_loop_breaker"
    # Subsequent calls stay denied because the mandate tripped.
    assert decisions[3]["decision"] == "deny"
    assert decisions[3]["reason"] == "mandate_circuit_tripped"
    mandate = client.get("/console/mandates").json()["mandates"]
    tripped = next(m for m in mandate if m["id"] == mandate_id)
    assert tripped["status"] == "tripped"


def test_kill_switch_revoke(client: TestClient, demo: dict, auth_header: dict):
    allowed = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="kill-1").json()
    assert allowed["decision"] == "allow"
    revoked = client.post(f"/v1/mandates/{demo['mandate_id']}/revoke", headers=auth_header)
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    denied = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="kill-2")
    assert denied.json()["decision"] == "deny"
    assert denied.json()["reason"] == "mandate_revoked"


def test_emergency_freeze(client: TestClient, demo: dict):
    frozen = client.post("/console/emergency/freeze")
    assert frozen.json()["frozen"] is True
    denied = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="freeze-1")
    assert denied.json()["reason"] == "emergency_freeze"
    client.post("/console/emergency/unfreeze")
    allowed = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="freeze-2")
    assert allowed.json()["decision"] == "allow"


def test_twenty_thread_race_cannot_overspend(db_path, client: TestClient, demo: dict):
    mandate = create_mandate(
        demo["api_key_id"],
        {
            "name": "race",
            "agent_id": "agent_race",
            "per_call_max_usd": "0.10",
            "per_task_max_usd": "1.00",
            "max_calls_per_task": 50,
            "max_calls_per_minute": 100,
            "windows": [{"name": "hourly", "duration_seconds": 3600, "max_usd": "10.00"}],
            "allow": ["stress:*"],
            "deny": [],
        },
    )

    def one(i: int):
        return authorize(
            api_key_id=demo["api_key_id"],
            mandate_id=mandate["id"],
            task_id="race_task",
            estimated_usd="0.10",
            venue="stress:race",
            args_hash=f"race-{i}",
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(one, range(20)))

    allowed = [r for r in results if r["decision"] == "allow"]
    denied = [r for r in results if r["decision"] == "deny"]
    assert len(allowed) == 10
    assert len(denied) == 10
    reserved = sum(parse_usd(r["estimated_usd"]) for r in allowed)
    assert reserved == parse_usd("1.00")
    assert all(r["reason"] == "per_task_max_exceeded" for r in denied)

    # Settling every hold still cannot exceed the cap.
    for item in allowed:
        settle(api_key_id=demo["api_key_id"], hold_id=item["hold_id"], settled_usd="0.10")
    from mandaterail_server.db import reader

    with reader() as conn:
        task = conn.fetchone(
            "SELECT spent_nano, pending_nano FROM tasks WHERE mandate_id = ? AND task_id = ?",
            (mandate["id"], "race_task"),
        )
    assert int(task["spent_nano"]) == parse_usd("1.00")
    assert int(task["pending_nano"]) == 0


def test_max_calls_per_task(client: TestClient, demo: dict):
    created = client.post(
        "/console/mandates",
        json={
            "api_key_id": demo["api_key_id"],
            "name": "calls",
            "agent_id": "agent_calls",
            "per_call_max_usd": "0.01",
            "per_task_max_usd": "10.00",
            "max_calls_per_task": 2,
            "max_calls_per_minute": 60,
            "windows": [{"name": "hourly", "duration_seconds": 3600, "max_usd": "10.00"}],
            "allow": ["openai:*"],
            "deny": [],
        },
    )
    mandate_id = created.json()["id"]
    for i in range(2):
        resp = _auth(client, demo["api_key"], mandate_id, estimated_usd="0.01", args_hash=f"c{i}", task_id="ct")
        assert resp.json()["decision"] == "allow"
        client.post(
            "/v1/release",
            json={"hold_id": resp.json()["hold_id"]},
            headers={"Authorization": f"Bearer {demo['api_key']}"},
        )
    third = _auth(client, demo["api_key"], mandate_id, estimated_usd="0.01", args_hash="c2", task_id="ct")
    assert third.json()["decision"] == "deny"
    assert third.json()["reason"] == "max_calls_per_task_exceeded"


def test_idempotent_authorize(client: TestClient, demo: dict):
    first = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="idemp", idempotency_key="same-key")
    second = _auth(client, demo["api_key"], demo["mandate_id"], args_hash="idemp", idempotency_key="same-key")
    assert first.json()["hold_id"] == second.json()["hold_id"]
    assert second.json().get("idempotent_replay") is True
