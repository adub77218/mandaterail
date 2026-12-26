from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "test.db"
    monkeypatch.setenv("MANDATERAIL_DB", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("STRIPE_ISSUING_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_BILLING_WEBHOOK_SECRET", raising=False)
    monkeypatch.delenv("STRIPE_SECRET_KEY", raising=False)
    monkeypatch.delenv("CURSOR_APP_ID", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("MANDATERAIL_ENV", raising=False)
    monkeypatch.delenv("MANDATERAIL_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("MANDATERAIL_RATE_IP_PER_MIN", raising=False)
    monkeypatch.delenv("MANDATERAIL_RATE_KEY_PER_MIN", raising=False)
    monkeypatch.delenv("MANDATERAIL_WS_MAX_CONNECTIONS", raising=False)
    from mandaterail_server import db
    from mandaterail_server.limits import reset_limits

    reset_limits()
    db.reset_init_flag()
    db.init_db()
    return path


@pytest.fixture()
def client(db_path: Path) -> TestClient:
    from mandaterail_server.app import app
    from mandaterail_server.enforcer import ensure_demo_workspace

    ensure_demo_workspace()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def demo(client: TestClient) -> dict:
    response = client.get("/console/bootstrap")
    assert response.status_code == 200
    return response.json()["demo"]


@pytest.fixture()
def auth_header(demo: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {demo['api_key']}"}
