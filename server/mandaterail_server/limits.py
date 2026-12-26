"""Sliding-window rate limits, request body caps, and security headers."""

from __future__ import annotations

import os
import time
from collections import defaultdict, deque

from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 64 * 1024

SECURITY_HEADERS = (
    (
        b"content-security-policy",
        b"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        b"font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; connect-src 'self' ws: wss:; "
        b"frame-ancestors 'none'; base-uri 'self'; form-action 'self'",
    ),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"strict-origin-when-cross-origin"),
)


def _int_env(name: str, default: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return max(1, value)


def ip_limit() -> int:
    return _int_env("MANDATERAIL_RATE_IP_PER_MIN", 3000)


def key_limit() -> int:
    return _int_env("MANDATERAIL_RATE_KEY_PER_MIN", 2000)


def ws_limit() -> int:
    return _int_env("MANDATERAIL_WS_MAX_CONNECTIONS", 32)


class SlidingWindow:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def hit(self, key: str, limit: int, window_s: float = 60.0) -> tuple[bool, int]:
        now = time.monotonic()
        bucket = self._hits[key]
        cutoff = now - window_s
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            retry = max(1, int(window_s - (now - bucket[0])) + 1)
            return False, retry
        bucket.append(now)
        return True, 0


_WINDOW = SlidingWindow()


def reset_limits() -> None:
    _WINDOW._hits.clear()


def client_ip(scope: Scope) -> str:
    client = scope.get("client")
    if client and client[0]:
        return str(client[0])
    return "unknown"


def presented_api_key(scope: Scope) -> str | None:
    headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers") or []}
    x_api = (headers.get("x-api-key") or "").strip()
    if x_api:
        return x_api
    auth = headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        return token or None
    return None


async def _send_json(send: Send, status: int, body: bytes, extra: list[tuple[bytes, bytes]] | None = None) -> None:
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode("ascii")),
        *SECURITY_HEADERS,
    ]
    if extra:
        headers.extend(extra)
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class GuardMiddleware:
    """Reject oversized bodies and enforce per-IP / per-key sliding windows."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in scope.get("headers") or []}
        length_raw = headers.get("content-length")
        if length_raw:
            try:
                if int(length_raw) > MAX_BODY_BYTES:
                    await _send_json(send, 413, b'{"code":"payload_too_large","message":"request body exceeds 64 KB"}')
                    return
            except ValueError:
                await _send_json(send, 400, b'{"code":"invalid_request","message":"invalid Content-Length"}')
                return

        ip_ok, ip_retry = _WINDOW.hit(f"ip:{client_ip(scope)}", ip_limit())
        if not ip_ok:
            await _send_json(
                send,
                429,
                b'{"code":"rate_limited","message":"too many requests"}',
                [(b"retry-after", str(ip_retry).encode("ascii"))],
            )
            return

        raw_key = presented_api_key(scope)
        if raw_key:
            from .ids import hash_secret

            key_ok, key_retry = _WINDOW.hit(f"key:{hash_secret(raw_key)}", key_limit())
            if not key_ok:
                await _send_json(
                    send,
                    429,
                    b'{"code":"rate_limited","message":"too many requests"}',
                    [(b"retry-after", str(key_retry).encode("ascii"))],
                )
                return

        chunks: list[bytes] = []
        received = 0
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            if message["type"] != "http.request":
                continue
            chunk = message.get("body") or b""
            received += len(chunk)
            if received > MAX_BODY_BYTES:
                await _send_json(send, 413, b'{"code":"payload_too_large","message":"request body exceeds 64 KB"}')
                return
            chunks.append(chunk)
            more = bool(message.get("more_body"))
        body = b"".join(chunks)
        replayed = False

        async def replay_receive() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                existing = list(message.get("headers") or [])
                names = {name.lower() for name, _ in existing}
                for header in SECURITY_HEADERS:
                    if header[0] not in names:
                        existing.append(header)
                message = {**message, "headers": existing}
            await send(message)

        await self.app(scope, replay_receive, send_with_headers)
