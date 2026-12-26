"""HTTP client for the MandateRail spend-enforcer API."""

from __future__ import annotations

import hashlib
import json
import os
from typing import Any

import httpx


class MandateDenied(RuntimeError):
    def __init__(self, reason: str, payload: dict[str, Any] | None = None):
        super().__init__(f"MandateRail denied spend: {reason}")
        self.reason = reason
        self.payload = payload or {}


class MandateTimeout(RuntimeError):
    """Raised when the enforcer does not answer before the fail-closed timeout."""


def hash_args(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class MandateClient:
    """Authorize → call → settle/release against MandateRail.

    Fail-closed: network errors and timeouts raise MandateTimeout and never
    fall through to the underlying model or tool.
    """

    def __init__(
        self,
        api_key: str | None = None,
        mandate_id: str | None = None,
        base_url: str | None = None,
        timeout_s: float = 0.25,
        task_id: str | None = None,
    ):
        self.api_key = api_key or os.environ.get("MANDATERAIL_API_KEY") or ""
        self.mandate_id = mandate_id or os.environ.get("MANDATERAIL_MANDATE_ID") or ""
        self.base_url = (base_url or os.environ.get("MANDATERAIL_URL") or "http://127.0.0.1:8787").rstrip("/")
        self.timeout_s = timeout_s
        self.task_id = task_id or os.environ.get("MANDATERAIL_TASK_ID") or "task_default"
        if not self.api_key:
            raise ValueError("api_key is required (or set MANDATERAIL_API_KEY)")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            with httpx.Client(timeout=self.timeout_s) as client:
                response = client.post(f"{self.base_url}{path}", json=body, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise MandateTimeout(f"MandateRail timed out after {self.timeout_s}s (fail-closed)") from exc
        except httpx.HTTPError as exc:
            raise MandateTimeout(f"MandateRail unreachable (fail-closed): {exc}") from exc
        if response.status_code >= 500:
            raise MandateTimeout(f"MandateRail error {response.status_code} (fail-closed)")
        if response.status_code >= 400:
            raise MandateDenied(f"http_{response.status_code}", _safe_json(response))
        data = response.json()
        if not isinstance(data, dict):
            raise MandateTimeout("MandateRail returned a non-object response (fail-closed)")
        return data

    def authorize(
        self,
        estimated_usd: str,
        venue: str,
        args: Any = None,
        *,
        mandate_id: str | None = None,
        task_id: str | None = None,
        args_hash: str | None = None,
        idempotency_key: str | None = None,
        tool: str | None = None,
        open_ended: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(estimated_usd, str):
            raise TypeError("estimated_usd must be a decimal string, never a float")
        payload = {
            "mandate_id": mandate_id or self.mandate_id,
            "task_id": task_id or self.task_id,
            "estimated_usd": estimated_usd,
            "venue": venue,
            "args_hash": args_hash or hash_args(args if args is not None else {"venue": venue}),
            "idempotency_key": idempotency_key,
            "tool": tool,
            "open_ended": open_ended,
        }
        result = self._post("/v1/authorize", payload)
        if result.get("decision") != "allow":
            raise MandateDenied(str(result.get("reason") or "denied"), result)
        return result

    def settle(self, hold_id: str, settled_usd: str) -> dict[str, Any]:
        if not isinstance(settled_usd, str):
            raise TypeError("settled_usd must be a decimal string, never a float")
        return self._post("/v1/settle", {"hold_id": hold_id, "settled_usd": settled_usd})

    def release(self, hold_id: str, reason: str = "released") -> dict[str, Any]:
        return self._post("/v1/release", {"hold_id": hold_id, "reason": reason})

    def revoke(self, mandate_id: str | None = None) -> dict[str, Any]:
        mid = mandate_id or self.mandate_id
        return self._post(f"/v1/mandates/{mid}/revoke", {})


def _safe_json(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
        return data if isinstance(data, dict) else {"body": data}
    except Exception:
        return {"text": response.text}
