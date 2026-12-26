from __future__ import annotations

from fastapi.testclient import TestClient


def test_console_requires_viewer_when_published(client: TestClient, monkeypatch):
    monkeypatch.setenv("CURSOR_APP_ID", "app_test_mandaterail")
    monkeypatch.setenv("CURSOR_APP_IDENTITY_ISSUER", "https://identity.example.invalid")
    denied = client.get("/console/bootstrap")
    assert denied.status_code == 401
    freeze = client.post("/console/emergency/freeze")
    assert freeze.status_code == 401
    ledger = client.get("/v1/ledger")
    assert ledger.status_code == 401
    checkout = client.post("/v1/billing/checkout", json={"plan": "team"})
    assert checkout.status_code == 401


def test_console_open_for_local_simulated_viewer(client: TestClient):
    response = client.get("/console/bootstrap")
    assert response.status_code == 200
    assert response.json()["demo"]["api_key"].startswith("mr_live_")
