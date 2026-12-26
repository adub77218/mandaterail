"""Decorator guard: @guard.limit(...) around any spend-bearing call."""

from __future__ import annotations

import functools
from typing import Any, Callable

from .client import MandateClient, hash_args


class Guard:
    def __init__(self, client: MandateClient):
        self.client = client

    def limit(
        self,
        estimated_usd: str,
        venue: str,
        *,
        settle_usd: str | None = None,
        mandate_id: str | None = None,
        task_id: str | None = None,
    ) -> Callable:
        if not isinstance(estimated_usd, str):
            raise TypeError("estimated_usd must be a decimal string")

        def decorator(fn: Callable) -> Callable:
            @functools.wraps(fn)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                hold = self.client.authorize(
                    estimated_usd,
                    venue,
                    args={"fn": fn.__name__, "args": args, "kwargs": kwargs},
                    mandate_id=mandate_id,
                    task_id=task_id,
                    tool=fn.__name__,
                )
                hold_id = hold["hold_id"]
                try:
                    result = fn(*args, **kwargs)
                except Exception:
                    self.client.release(hold_id, reason="call_failed")
                    raise
                actual = settle_usd or estimated_usd
                self.client.settle(hold_id, actual)
                return result

            return wrapper

        return decorator


def guard(client: MandateClient) -> Guard:
    return Guard(client)
