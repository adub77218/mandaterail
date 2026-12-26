"""Latency benchmark for POST /v1/authorize against a live uvicorn server.

Target: p99 < 50ms.
"""

from __future__ import annotations

import os
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    k = (len(ordered) - 1) * (p / 100.0)
    lo = int(k)
    hi = min(lo + 1, len(ordered) - 1)
    frac = k - lo
    return ordered[lo] * (1 - frac) + ordered[hi] * frac


def free_port() -> int:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def main() -> int:
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    port = free_port()
    env = os.environ.copy()
    env["MANDATERAIL_DB"] = tmp.name
    env.pop("DATABASE_URL", None)
    env["PYTHONPATH"] = str(ROOT)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "mandaterail_server.app:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(ROOT),
        env=env,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                if httpx.get(f"{base}/health", timeout=0.5).status_code == 200:
                    break
            except Exception:
                time.sleep(0.05)
        else:
            print("server failed to start")
            return 1

        boot = httpx.get(f"{base}/console/bootstrap", timeout=5).json()["demo"]
        headers = {"Authorization": f"Bearer {boot['api_key']}"}
        created = httpx.post(
            f"{base}/console/mandates",
            json={
                "api_key_id": boot["api_key_id"],
                "name": "latency-bench",
                "agent_id": "agent_bench",
                "per_call_max_usd": "0.05",
                "per_task_max_usd": "1.00",
                "max_calls_per_task": 10,
                "max_calls_per_minute": 100000,
                "windows": [
                    {"name": "hourly", "duration_seconds": 3600, "max_usd": "1000.00"},
                    {"name": "daily", "duration_seconds": 86400, "max_usd": "10000.00"},
                ],
                "allow": ["openai:*"],
                "deny": [],
            },
            timeout=5,
        )
        created.raise_for_status()
        mandate_id = created.json()["id"]
        n = int(os.environ.get("MANDATERAIL_BENCH_N", "400"))
        warmup = 30
        latencies: list[float] = []
        with httpx.Client(timeout=2.0) as client:
            for i in range(warmup + n):
                body = {
                    "mandate_id": mandate_id,
                    "task_id": f"bench_{i}",
                    "estimated_usd": "0.01",
                    "venue": "openai:gpt-4.1",
                    "args_hash": f"bench-hash-{i}",
                }
                started = time.perf_counter()
                response = client.post(f"{base}/v1/authorize", json=body, headers=headers)
                elapsed_ms = (time.perf_counter() - started) * 1000
                if response.status_code != 200 or response.json().get("decision") != "allow":
                    print("authorize failed", response.status_code, response.text)
                    return 1
                hold_id = response.json()["hold_id"]
                client.post(
                    f"{base}/v1/settle",
                    json={"hold_id": hold_id, "settled_usd": "0.01"},
                    headers=headers,
                )
                if i >= warmup:
                    latencies.append(elapsed_ms)

        p50 = percentile(latencies, 50)
        p95 = percentile(latencies, 95)
        p99 = percentile(latencies, 99)
        mean = statistics.mean(latencies)
        print(
            f"n={len(latencies)} mean={mean:.3f}ms p50={p50:.3f}ms p95={p95:.3f}ms "
            f"p99={p99:.3f}ms max={max(latencies):.3f}ms"
        )
        if p99 >= 50:
            print("FAIL: p99 exceeds 50ms")
            return 1
        print("PASS: p99 < 50ms")
        return 0
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
