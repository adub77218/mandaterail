from __future__ import annotations

from fastapi.testclient import TestClient


def test_health(client: TestClient):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["ok"] is True


def test_missing_api_key(client: TestClient, demo: dict):
    response = client.post(
        "/v1/authorize",
        json={
            "mandate_id": demo["mandate_id"],
            "task_id": "t",
            "estimated_usd": "0.01",
            "venue": "openai:gpt-4.1",
            "args_hash": "z",
        },
    )
    assert response.status_code == 401


def test_console_create_key_and_mandate(client: TestClient):
    key = client.post("/console/keys", json={"name": "ci"}).json()
    assert key["api_key"].startswith("mr_live_")
    mandate = client.post(
        "/console/mandates",
        json={
            "api_key_id": key["id"],
            "per_call_max_usd": "1.00",
            "per_task_max_usd": "5.00",
            "agent_id": "agent_ci",
        },
    )
    assert mandate.status_code == 200
    assert mandate.json()["id"].startswith("bme_")
    assert mandate.json()["immutable_on_issue"] is True


def test_websocket_feed_hello_and_event(client: TestClient, demo: dict, auth_header: dict):
    with client.websocket_connect("/ws/feed") as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        client.post(
            "/v1/authorize",
            json={
                "mandate_id": demo["mandate_id"],
                "task_id": "ws_task",
                "estimated_usd": "0.02",
                "venue": "openai:gpt-4.1",
                "args_hash": "ws-1",
            },
            headers=auth_header,
        )
        event = ws.receive_json()
        assert event["type"] in {"allow", "deny"}
        ws.send_text("ping")


def test_console_stress_race_live(client: TestClient):
    response = client.post("/console/stress", json={"kind": "race"})
    assert response.status_code == 200
    body = response.json()
    assert body["live"] is True
    assert body["allowed"] == 10
    assert body["denied"] == 10
    assert body["reserved_usd"] == "1"


def test_console_stress_runaway_live(client: TestClient):
    response = client.post("/console/stress", json={"kind": "runaway"})
    assert response.status_code == 200
    body = response.json()
    decisions = [r["decision"] for r in body["results"]]
    assert decisions[0] == "allow"
    assert "deny" in decisions
    assert body["mandate"]["status"] == "tripped"
