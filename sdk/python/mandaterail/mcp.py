"""MCP tool middleware: reserve spend before invoking a tool."""

from __future__ import annotations

import functools
from typing import Any, Callable

from .client import MandateClient, hash_args


def wrap_mcp_tool(
    fn: Callable,
    mandate_id: str,
    *,
    api_key: str | None = None,
    rail: MandateClient | None = None,
    estimated_usd: str = "0.01",
    tool_name: str | None = None,
    base_url: str | None = None,
    timeout_s: float = 0.25,
) -> Callable:
    """Wrap an MCP tool handler so every invocation is authorized first."""
    if not isinstance(estimated_usd, str):
        raise TypeError("estimated_usd must be a decimal string")
    engine = rail or MandateClient(
        api_key=api_key,
        mandate_id=mandate_id,
        base_url=base_url,
        timeout_s=timeout_s,
    )
    name = tool_name or getattr(fn, "__name__", "mcp_tool")
    venue = f"mcp:{name}"

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        hold = engine.authorize(
            estimated_usd,
            venue,
            args={"args": args, "kwargs": kwargs},
            tool=name,
            args_hash=hash_args({"tool": name, "args": args, "kwargs": kwargs}),
        )
        try:
            result = fn(*args, **kwargs)
        except Exception:
            engine.release(hold["hold_id"], reason="mcp_tool_error")
            raise
        engine.settle(hold["hold_id"], estimated_usd)
        return result

    wrapper.mandaterail = engine  # type: ignore[attr-defined]
    return wrapper
