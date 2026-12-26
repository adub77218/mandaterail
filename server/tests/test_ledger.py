from __future__ import annotations

from fastapi.testclient import TestClient

from mandaterail_server.db import transaction
from mandaterail_server.ledger import verify_chain


def test_hash_chain_verifies_after_decisions(client: TestClient, demo: dict, auth_header: dict):
    client.post(
        "/v1/authorize",
        json={
            "mandate_id": demo["mandate_id"],
            "task_id": "led",
            "estimated_usd": "0.05",
            "venue": "openai:gpt-4.1",
            "args_hash": "ledger-1",
        },
        headers=auth_header,
    )
    verify = client.get("/v1/ledger/verify")
    assert verify.status_code == 200
    body = verify.json()
    assert body["ok"] is True
    assert body["entries"] >= 2
    assert body["reason"] == "chain_intact"


def test_tamper_detection(client: TestClient, demo: dict, auth_header: dict):
    allowed = client.post(
        "/v1/authorize",
        json={
            "mandate_id": demo["mandate_id"],
            "task_id": "led2",
            "estimated_usd": "0.05",
            "venue": "openai:gpt-4.1",
            "args_hash": "ledger-2",
        },
        headers=auth_header,
    )
    assert allowed.json()["decision"] == "allow"
    with transaction() as conn:
        conn.execute("UPDATE ledger SET payload_json = ? WHERE seq = (SELECT MAX(seq) FROM ledger)", ('{"tampered":true}',))
        result = verify_chain(conn)
    assert result["ok"] is False
    assert result["reason"] == "entry_hash_mismatch"
    api = client.get("/v1/ledger/verify").json()
    assert api["ok"] is False
