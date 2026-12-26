from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "sdk" / "python"))
sys.path.insert(0, str(ROOT / "server"))

from fastapi.testclient import TestClient

from mandaterail import MandateClient, MandateDenied, MandateTimeout, guard, wrap_mcp_tool, wrap_openai
from mandaterail_server.app import app
from mandaterail_server.db import init_db, reset_init_flag
from mandaterail_server.enforcer import ensure_demo_workspace


@pytest.fixture()
def live(tmp_path, monkeypatch):
    db = tmp_path / "sdk.db"
    monkeypatch.setenv("MANDATERAIL_DB", str(db))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    reset_init_flag()
    init_db()
    demo = ensure_demo_workspace()
    with TestClient(app) as client:
        yield demo, client


def _bind(rail: MandateClient, http: TestClient) -> None:
    def _post(path: str, body: dict):
        headers = rail._headers()
        try:
            response = http.post(path, json=body, headers=headers)
        except Exception as exc:  # pragma: no cover
            raise
        if response.status_code >= 400:
            from mandaterail.client import MandateDenied

            raise MandateDenied(f"http_{response.status_code}", response.json() if response.headers.get("content-type", "").startswith("application/json") else {})
        return response.json()

    rail._post = _post  # type: ignore[method-assign]


def test_client_authorize_settle(live):
    demo, http = live
    rail = MandateClient(api_key=demo["api_key"], mandate_id=demo["mandate_id"], timeout_s=1)
    _bind(rail, http)
    hold = rail.authorize("0.05", "openai:gpt-4.1", args={"q": "hi"})
    assert hold["decision"] == "allow"
    settled = rail.settle(hold["hold_id"], "0.04")
    assert settled["decision"] == "settled"


def test_client_deny_raises(live):
    demo, http = live
    rail = MandateClient(api_key=demo["api_key"], mandate_id=demo["mandate_id"], timeout_s=1)
    _bind(rail, http)
    with pytest.raises(MandateDenied) as exc:
        rail.authorize("9.00", "openai:gpt-4.1", args={"q": "too-much"})
    assert exc.value.reason == "per_call_max_exceeded"


def test_float_rejected(live):
    demo, http = live
    rail = MandateClient(api_key=demo["api_key"], mandate_id=demo["mandate_id"])
    with pytest.raises(TypeError):
        rail.authorize(0.05, "openai:gpt-4.1")  # type: ignore[arg-type]


def test_fail_closed_timeout():
    rail = MandateClient(
        api_key="mr_live_dummy",
        mandate_id="bme_dummy",
        base_url="http://127.0.0.1:1",
        timeout_s=0.05,
    )
    with pytest.raises(MandateTimeout):
        rail.authorize("0.01", "openai:gpt-4.1", args={"x": 1})


def test_guard_decorator(live):
    demo, http = live
    rail = MandateClient(api_key=demo["api_key"], mandate_id=demo["mandate_id"], timeout_s=1)
    _bind(rail, http)
    g = guard(rail)

    @g.limit("0.02", "openai:gpt-4.1-mini")
    def ping(x: int) -> int:
        return x + 1

    assert ping(41) == 42


def test_wrap_mcp_tool(live):
    demo, http = live
    rail = MandateClient(api_key=demo["api_key"], mandate_id=demo["mandate_id"], timeout_s=1)
    _bind(rail, http)

    def stripe_refund(amount: str) -> str:
        return f"refunded {amount}"

    wrapped = wrap_mcp_tool(stripe_refund, demo["mandate_id"], rail=rail, estimated_usd="0.01", tool_name="stripe.refund")
    assert wrapped("1.00") == "refunded 1.00"


def test_wrap_openai(live):
    demo, http = live
    rail = MandateClient(api_key=demo["api_key"], mandate_id=demo["mandate_id"], timeout_s=1)
    _bind(rail, http)

    class Completions:
        def create(self, **kwargs):
            return {"id": "cmpl_1", "model": kwargs.get("model")}

    class Chat:
        completions = Completions()

    class FakeOpenAI:
        chat = Chat()

    client = wrap_openai(FakeOpenAI(), demo["mandate_id"], rail=rail, estimated_usd="0.02")
    result = client.chat.completions.create(model="gpt-4.1-mini", messages=[{"role": "user", "content": "hi"}])
    assert result["id"] == "cmpl_1"


def test_wrap_openai_releases_on_error(live):
    demo, http = live
    rail = MandateClient(api_key=demo["api_key"], mandate_id=demo["mandate_id"], timeout_s=1)
    _bind(rail, http)

    class Completions:
        def create(self, **kwargs):
            raise RuntimeError("upstream down")

    class Chat:
        completions = Completions()

    class FakeOpenAI:
        chat = Chat()

    client = wrap_openai(FakeOpenAI(), demo["mandate_id"], rail=rail, estimated_usd="0.02")
    with pytest.raises(RuntimeError):
        client.chat.completions.create(model="gpt-4.1-mini", messages=[])
