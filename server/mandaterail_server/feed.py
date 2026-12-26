"""In-process WebSocket fan-out for the live enforcement stream."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import WebSocket


class FeedHub:
    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    async def connect(self, ws: WebSocket, max_clients: int) -> bool:
        await ws.accept()
        async with self._lock:
            if len(self._clients) >= max_clients:
                await ws.close(code=1008)
                return False
            self._clients.add(ws)
        return True

    def client_count(self) -> int:
        return len(self._clients)

    async def disconnect(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    async def broadcast(self, event: dict[str, Any]) -> None:
        payload = json.dumps(event, separators=(",", ":"), default=str)
        async with self._lock:
            clients = list(self._clients)
        stale: list[WebSocket] = []
        for ws in clients:
            try:
                await ws.send_text(payload)
            except Exception:
                stale.append(ws)
        if stale:
            async with self._lock:
                for ws in stale:
                    self._clients.discard(ws)

    def publish(self, event: dict[str, Any]) -> None:
        """Thread-safe publish from sync request handlers."""
        loop = self._loop
        if loop is None or not loop.is_running():
            return
        asyncio.run_coroutine_threadsafe(self.broadcast(event), loop)


hub = FeedHub()
