"""Drop-in OpenAI client wrapper that reserves spend before each completion."""

from __future__ import annotations

from typing import Any

from .client import MandateClient, hash_args

# Conservative per-call estimates as decimal strings (never floats).
_MODEL_ESTIMATES = {
    "gpt-4.1": "0.08",
    "gpt-4.1-mini": "0.02",
    "gpt-4o": "0.06",
    "gpt-4o-mini": "0.01",
    "o3": "0.12",
    "o4-mini": "0.03",
}


def _estimate(model: str, override: str | None) -> str:
    if override is not None:
        if not isinstance(override, str):
            raise TypeError("estimated_usd must be a decimal string")
        return override
    return _MODEL_ESTIMATES.get(model, "0.05")


class _Completions:
    def __init__(self, inner: Any, rail: MandateClient, estimated_usd: str | None):
        self._inner = inner
        self._rail = rail
        self._estimated_usd = estimated_usd

    def create(self, *args: Any, **kwargs: Any) -> Any:
        model = str(kwargs.get("model") or (args[0] if args else "unknown"))
        venue = f"openai:{model}"
        estimate = _estimate(model, self._estimated_usd)
        hold = self._rail.authorize(
            estimate,
            venue,
            args={"model": model, "messages": kwargs.get("messages"), "args": args},
            tool="openai.chat.completions.create",
            args_hash=hash_args({"model": model, "messages": kwargs.get("messages")}),
        )
        try:
            result = self._inner.create(*args, **kwargs)
        except Exception:
            self._rail.release(hold["hold_id"], reason="openai_error")
            raise
        self._rail.settle(hold["hold_id"], estimate)
        return result


class _Chat:
    def __init__(self, inner: Any, rail: MandateClient, estimated_usd: str | None):
        self.completions = _Completions(inner.completions, rail, estimated_usd)
        self._inner = inner


class GuardedOpenAI:
    def __init__(self, inner: Any, rail: MandateClient, estimated_usd: str | None):
        self._inner = inner
        self.chat = _Chat(inner.chat, rail, estimated_usd)
        self.mandaterail = rail

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def wrap_openai(
    client: Any,
    mandate_id: str,
    api_key: str | None = None,
    *,
    rail: MandateClient | None = None,
    estimated_usd: str | None = None,
    base_url: str | None = None,
    timeout_s: float = 0.25,
) -> GuardedOpenAI:
    """Return a drop-in OpenAI client that fail-closes through MandateRail."""
    engine = rail or MandateClient(
        api_key=api_key,
        mandate_id=mandate_id,
        base_url=base_url,
        timeout_s=timeout_s,
    )
    if not engine.mandate_id:
        engine.mandate_id = mandate_id
    return GuardedOpenAI(client, engine, estimated_usd)
