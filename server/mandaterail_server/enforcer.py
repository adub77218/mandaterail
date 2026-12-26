"""Atomic two-phase spend reservation and Bounded Mandate Envelope enforcement."""

from __future__ import annotations

import json
from typing import Any

from .clock import isoformat, minus_seconds, parse_iso, plus_seconds, utcnow
from .db import Connection, get_meta, reader, set_meta, transaction
from .feed import hub
from .globs import venue_allowed
from .ids import new_id
from .ledger import append_ledger
from .money import MoneyError, format_usd, parse_usd

HOLD_TTL_SECONDS = 45
DEFAULT_DUPLICATE_WINDOW = 20
FREEZE_KEY = "emergency_freeze"


class EnforceError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _json_list(raw: str) -> list[Any]:
    value = json.loads(raw)
    if not isinstance(value, list):
        raise EnforceError(500, "corrupt_policy", "policy list is corrupt")
    return value


def _windows(raw: str) -> list[dict[str, Any]]:
    items = _json_list(raw)
    out = []
    for item in items:
        if not isinstance(item, dict):
            raise EnforceError(500, "corrupt_policy", "window entry is corrupt")
        name = str(item.get("name") or "")
        duration = int(item.get("duration_seconds") or 0)
        max_usd = item.get("max_usd")
        if not name or duration <= 0:
            raise EnforceError(500, "corrupt_policy", "window entry is invalid")
        out.append(
            {
                "name": name,
                "duration_seconds": duration,
                "max_nano": parse_usd(max_usd if isinstance(max_usd, str) else str(max_usd)),
            }
        )
    return out


def _mandate_public(row: dict[str, Any]) -> dict[str, Any]:
    windows = json.loads(row["windows_json"])
    return {
        "id": row["id"],
        "api_key_id": row["api_key_id"],
        "agent_id": row["agent_id"],
        "name": row["name"],
        "currency": row["currency"],
        "per_call_max_usd": format_usd(int(row["per_call_max_nano"])),
        "per_task_max_usd": format_usd(int(row["per_task_max_nano"])),
        "max_calls_per_task": int(row["max_calls_per_task"]),
        "max_calls_per_minute": int(row["max_calls_per_minute"]),
        "duplicate_window_seconds": int(row["duplicate_window_seconds"]),
        "duplicate_strikes_to_trip": int(row["duplicate_strikes_to_trip"]),
        "windows": windows,
        "allow": json.loads(row["allow_globs_json"]),
        "deny": json.loads(row["deny_globs_json"]),
        "expires_at": row["expires_at"],
        "allow_open_ended": bool(row["allow_open_ended"]),
        "status": row["status"],
        "created_at": row["created_at"],
        "revoked_at": row["revoked_at"],
        "tripped_at": row["tripped_at"],
        "trip_reason": row["trip_reason"],
        "immutable_on_issue": True,
    }


def _remaining(
    conn: Connection,
    mandate: dict[str, Any],
    task_id: str,
) -> dict[str, Any]:
    task = conn.fetchone(
        "SELECT spent_nano, pending_nano, call_count FROM tasks WHERE mandate_id = ? AND task_id = ?",
        (mandate["id"], task_id),
    )
    spent = int(task["spent_nano"]) if task else 0
    pending = int(task["pending_nano"]) if task else 0
    calls = int(task["call_count"]) if task else 0
    per_task_left = max(0, int(mandate["per_task_max_nano"]) - spent - pending)
    windows_out = []
    now = utcnow()
    for window in _windows(mandate["windows_json"]):
        used = _window_used(conn, mandate["id"], window["duration_seconds"], now)
        windows_out.append(
            {
                "name": window["name"],
                "max_usd": format_usd(window["max_nano"]),
                "used_usd": format_usd(used),
                "remaining_usd": format_usd(max(0, window["max_nano"] - used)),
            }
        )
    return {
        "per_task_usd": format_usd(per_task_left),
        "per_task_spent_usd": format_usd(spent),
        "per_task_pending_usd": format_usd(pending),
        "task_calls": calls,
        "task_calls_remaining": max(0, int(mandate["max_calls_per_task"]) - calls),
        "windows": windows_out,
    }


def _window_used(conn: Connection, mandate_id: str, duration_seconds: int, now) -> int:
    cutoff = minus_seconds(duration_seconds, now)
    rows = conn.fetchall(
        """
        SELECT status, estimated_nano, settled_nano, created_at, settled_at
        FROM holds
        WHERE mandate_id = ? AND status IN ('pending', 'settled')
        """,
        (mandate_id,),
    )
    total = 0
    cutoff_dt = parse_iso(cutoff)
    for row in rows:
        if row["status"] == "pending":
            if parse_iso(str(row["created_at"])) >= cutoff_dt:
                total += int(row["estimated_nano"])
        elif row["status"] == "settled":
            stamp = row["settled_at"] or row["created_at"]
            if parse_iso(str(stamp)) >= cutoff_dt:
                total += int(row["settled_nano"] or 0)
    return total


def _expire_holds(conn: Connection) -> list[dict[str, Any]]:
    now = isoformat()
    expired = conn.fetchall(
        "SELECT * FROM holds WHERE status = 'pending' AND expires_at <= ?",
        (now,),
    )
    released = []
    for hold in expired:
        _release_hold_row(conn, hold, reason="hold_expired")
        released.append(hold)
    return released


def _release_hold_row(conn: Connection, hold: dict[str, Any], reason: str) -> None:
    if hold["status"] != "pending":
        return
    estimated = int(hold["estimated_nano"])
    conn.execute(
        """
        UPDATE tasks
        SET pending_nano = CASE WHEN pending_nano >= ? THEN pending_nano - ? ELSE 0 END
        WHERE mandate_id = ? AND task_id = ?
        """,
        (estimated, estimated, hold["mandate_id"], hold["task_id"]),
    )
    conn.execute(
        "UPDATE holds SET status = 'released', released_at = ?, reason = ? WHERE id = ?",
        (isoformat(), reason, hold["id"]),
    )
    append_ledger(
        conn,
        "release",
        {
            "hold_id": hold["id"],
            "mandate_id": hold["mandate_id"],
            "task_id": hold["task_id"],
            "released_usd": format_usd(estimated),
            "reason": reason,
        },
        mandate_id=hold["mandate_id"],
        hold_id=hold["id"],
    )


def _bump_usage(conn: Connection, decision: str, settled_nano: int = 0) -> None:
    from .clock import day_key

    day = day_key()
    conn.execute(
        """
        INSERT INTO usage_counters(day, authorize_count, allow_count, deny_count, settle_count, settled_nano)
        VALUES (?, 0, 0, 0, 0, 0)
        ON CONFLICT(day) DO NOTHING
        """,
        (day,),
    )
    if decision == "allow":
        conn.execute(
            "UPDATE usage_counters SET authorize_count = authorize_count + 1, allow_count = allow_count + 1 WHERE day = ?",
            (day,),
        )
    elif decision == "deny":
        conn.execute(
            "UPDATE usage_counters SET authorize_count = authorize_count + 1, deny_count = deny_count + 1 WHERE day = ?",
            (day,),
        )
    elif decision == "settle":
        conn.execute(
            "UPDATE usage_counters SET settle_count = settle_count + 1, settled_nano = settled_nano + ? WHERE day = ?",
            (settled_nano, day),
        )


def _deny_result(
    *,
    reason: str,
    remaining: dict[str, Any] | None,
    mandate_id: str,
    hold_id: str | None = None,
) -> dict[str, Any]:
    return {
        "decision": "deny",
        "hold_id": hold_id,
        "reason": reason,
        "remaining": remaining,
        "mandate_id": mandate_id,
    }


def _mandate_block_reason(mandate: dict[str, Any], frozen: bool) -> str | None:
    if frozen:
        return "emergency_freeze"
    if mandate["status"] == "revoked":
        return "mandate_revoked"
    if mandate["status"] == "tripped":
        return "mandate_circuit_tripped"
    if mandate["status"] != "active":
        return f"mandate_{mandate['status']}"
    if mandate["expires_at"] and parse_iso(str(mandate["expires_at"])) <= utcnow():
        return "mandate_expired"
    return None


def _cap_block_reason(
    conn: Connection,
    mandate: dict[str, Any],
    task_id: str,
    estimated_nano: int,
    venue: str,
    open_ended: bool,
    *,
    count_this_call: bool,
) -> str | None:
    allowed, venue_reason = venue_allowed(
        venue,
        json.loads(mandate["allow_globs_json"]),
        json.loads(mandate["deny_globs_json"]),
    )
    if not allowed:
        return venue_reason
    if estimated_nano > int(mandate["per_call_max_nano"]):
        return "per_call_max_exceeded"
    if open_ended and not int(mandate["allow_open_ended"]):
        return "open_ended_requires_step_up"
    task = conn.fetchone(
        "SELECT * FROM tasks WHERE mandate_id = ? AND task_id = ?",
        (mandate["id"], task_id),
    )
    spent = int(task["spent_nano"]) if task else 0
    pending = int(task["pending_nano"]) if task else 0
    calls = int(task["call_count"]) if task else 0
    extra = estimated_nano if count_this_call else 0
    extra_calls = 1 if count_this_call else 0
    if spent + pending + extra > int(mandate["per_task_max_nano"]):
        return "per_task_max_exceeded"
    if calls + extra_calls > int(mandate["max_calls_per_task"]):
        return "max_calls_per_task_exceeded"
    minute_ago = minus_seconds(60)
    recent = conn.fetchone(
        "SELECT COUNT(*) AS n FROM call_events WHERE mandate_id = ? AND created_at >= ?",
        (mandate["id"], minute_ago),
    )
    if int(recent["n"] if recent else 0) + extra_calls > int(mandate["max_calls_per_minute"]):
        return "max_calls_per_minute_exceeded"
    now = utcnow()
    for window in _windows(mandate["windows_json"]):
        used = _window_used(conn, mandate["id"], window["duration_seconds"], now)
        if used + extra > window["max_nano"]:
            return f"window_exceeded:{window['name']}"
    return None


def _idempotent_replay(
    conn: Connection,
    existing: dict[str, Any],
    mandate: dict[str, Any],
    task_id: str,
    estimated_nano: int,
    venue: str,
    open_ended: bool,
    block: str | None,
) -> dict[str, Any]:
    remaining = _remaining(conn, mandate, task_id)
    mandate_id = str(mandate["id"])
    if block:
        return {
            **_deny_result(reason=block, remaining=remaining, mandate_id=mandate_id),
            "idempotent_replay": True,
        }
    if existing["decision"] != "allow":
        stored = json.loads(existing["remaining_json"])
        return {
            "decision": "deny",
            "hold_id": None,
            "reason": existing["reason"],
            "remaining": stored,
            "mandate_id": mandate_id,
            "idempotent_replay": True,
        }
    status = str(existing["status"])
    if status not in {"pending", "settled"}:
        reason = str(existing["reason"] or "hold_released")
        return {
            **_deny_result(reason=reason, remaining=remaining, mandate_id=mandate_id),
            "idempotent_replay": True,
        }
    cap_reason = _cap_block_reason(
        conn,
        mandate,
        str(existing["task_id"] or task_id),
        int(existing["estimated_nano"] or estimated_nano),
        str(existing["venue"] or venue),
        open_ended,
        count_this_call=False,
    )
    if cap_reason:
        return {
            **_deny_result(reason=cap_reason, remaining=remaining, mandate_id=mandate_id),
            "idempotent_replay": True,
        }
    stored = json.loads(existing["remaining_json"])
    result = {
        "decision": "allow",
        "hold_id": existing["id"],
        "reason": existing["reason"],
        "remaining": stored,
        "mandate_id": mandate_id,
        "idempotent_replay": True,
    }
    if status == "pending":
        result["expires_at"] = existing["expires_at"]
        result["estimated_usd"] = format_usd(int(existing["estimated_nano"]))
    return result


def authorize(
    *,
    api_key_id: str,
    mandate_id: str,
    task_id: str,
    estimated_usd: Any,
    venue: str,
    args_hash: str,
    idempotency_key: str | None = None,
    open_ended: bool = False,
    tool: str | None = None,
) -> dict[str, Any]:
    try:
        estimated_nano = parse_usd(estimated_usd)
    except MoneyError as exc:
        raise EnforceError(400, "invalid_amount", str(exc)) from exc
    if not mandate_id or not task_id or not venue or not args_hash:
        raise EnforceError(400, "invalid_request", "mandate_id, task_id, venue, and args_hash are required")

    events: list[dict[str, Any]] = []
    with transaction() as conn:
        expired = _expire_holds(conn)
        for hold in expired:
            events.append({"type": "release", "hold_id": hold["id"], "reason": "hold_expired"})

        mandate = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,))
        if mandate is None:
            raise EnforceError(404, "mandate_not_found", "mandate not found")
        if mandate["api_key_id"] != api_key_id:
            raise EnforceError(403, "mandate_forbidden", "mandate is not bound to this API key")

        frozen = get_meta(conn, FREEZE_KEY) == "1"
        remaining = _remaining(conn, mandate, task_id)
        block = _mandate_block_reason(mandate, frozen)

        if idempotency_key:
            existing = conn.fetchone(
                "SELECT * FROM holds WHERE mandate_id = ? AND idempotency_key = ?",
                (mandate_id, idempotency_key),
            )
            if existing:
                if existing["api_key_id"] != api_key_id:
                    raise EnforceError(403, "mandate_forbidden", "mandate is not bound to this API key")
                return _idempotent_replay(
                    conn,
                    existing,
                    mandate,
                    task_id,
                    estimated_nano,
                    venue,
                    open_ended,
                    block,
                )

        deny_reason: str | None = block
        if deny_reason is None:
            deny_reason = _cap_block_reason(
                conn,
                mandate,
                task_id,
                estimated_nano,
                venue,
                open_ended,
                count_this_call=True,
            )
            if deny_reason is None:
                strike_reason = _apply_duplicate_strike(conn, mandate, args_hash)
                if strike_reason:
                    deny_reason = strike_reason

        conn.execute(
            """
            INSERT INTO call_events(id, mandate_id, task_id, venue, args_hash, decision, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_id("call"),
                mandate_id,
                task_id,
                venue,
                args_hash,
                "deny" if deny_reason else "allow",
                isoformat(),
            ),
        )

        if deny_reason:
            remaining = _remaining(conn, mandate, task_id)
            hold_id = new_id("hld")
            conn.execute(
                """
                INSERT INTO holds(
                  id, mandate_id, api_key_id, task_id, estimated_nano, settled_nano, venue, args_hash,
                  idempotency_key, status, decision, reason, remaining_json, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, 'denied', 'deny', ?, ?, ?, ?)
                """,
                (
                    hold_id,
                    mandate_id,
                    api_key_id,
                    task_id,
                    estimated_nano,
                    venue,
                    args_hash,
                    idempotency_key,
                    deny_reason,
                    json.dumps(remaining, separators=(",", ":")),
                    isoformat(),
                    isoformat(),
                ),
            )
            entry = append_ledger(
                conn,
                "deny",
                {
                    "mandate_id": mandate_id,
                    "task_id": task_id,
                    "venue": venue,
                    "tool": tool,
                    "args_hash": args_hash,
                    "estimated_usd": format_usd(estimated_nano),
                    "reason": deny_reason,
                },
                mandate_id=mandate_id,
                hold_id=hold_id,
            )
            _bump_usage(conn, "deny")
            result = _deny_result(
                reason=deny_reason, remaining=remaining, mandate_id=mandate_id, hold_id=None
            )
            events.append(
                {
                    "type": "deny",
                    "mandate_id": mandate_id,
                    "task_id": task_id,
                    "venue": venue,
                    "reason": deny_reason,
                    "estimated_usd": format_usd(estimated_nano),
                    "remaining": remaining,
                    "ledger_seq": entry["seq"],
                    "entry_hash": entry["entry_hash"],
                }
            )
        else:
            task = conn.fetchone(
                "SELECT * FROM tasks WHERE mandate_id = ? AND task_id = ?",
                (mandate_id, task_id),
            )
            now = isoformat()
            if task is None:
                conn.execute(
                    """
                    INSERT INTO tasks(mandate_id, task_id, spent_nano, pending_nano, call_count, created_at)
                    VALUES (?, ?, 0, ?, 1, ?)
                    """,
                    (mandate_id, task_id, estimated_nano, now),
                )
            else:
                conn.execute(
                    """
                    UPDATE tasks
                    SET pending_nano = pending_nano + ?, call_count = call_count + 1
                    WHERE mandate_id = ? AND task_id = ?
                    """,
                    (estimated_nano, mandate_id, task_id),
                )
            hold_id = new_id("hld")
            expires_at = plus_seconds(HOLD_TTL_SECONDS)
            # remaining after reservation
            remaining = _remaining(conn, mandate, task_id)
            conn.execute(
                """
                INSERT INTO holds(
                  id, mandate_id, api_key_id, task_id, estimated_nano, settled_nano, venue, args_hash,
                  idempotency_key, status, decision, reason, remaining_json, created_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, NULL, ?, ?, ?, 'pending', 'allow', 'reserved', ?, ?, ?)
                """,
                (
                    hold_id,
                    mandate_id,
                    api_key_id,
                    task_id,
                    estimated_nano,
                    venue,
                    args_hash,
                    idempotency_key,
                    json.dumps(remaining, separators=(",", ":")),
                    now,
                    expires_at,
                ),
            )
            entry = append_ledger(
                conn,
                "allow",
                {
                    "hold_id": hold_id,
                    "mandate_id": mandate_id,
                    "task_id": task_id,
                    "venue": venue,
                    "tool": tool,
                    "args_hash": args_hash,
                    "estimated_usd": format_usd(estimated_nano),
                    "expires_at": expires_at,
                },
                mandate_id=mandate_id,
                hold_id=hold_id,
            )
            _bump_usage(conn, "allow")
            result = {
                "decision": "allow",
                "hold_id": hold_id,
                "reason": "reserved",
                "remaining": remaining,
                "mandate_id": mandate_id,
                "expires_at": expires_at,
                "estimated_usd": format_usd(estimated_nano),
            }
            events.append(
                {
                    "type": "allow",
                    "mandate_id": mandate_id,
                    "task_id": task_id,
                    "hold_id": hold_id,
                    "venue": venue,
                    "estimated_usd": format_usd(estimated_nano),
                    "remaining": remaining,
                    "ledger_seq": entry["seq"],
                    "entry_hash": entry["entry_hash"],
                }
            )

    for event in events:
        hub.publish(event)
    return result


def _apply_duplicate_strike(conn: Connection, mandate: dict[str, Any], args_hash: str) -> str | None:
    """Two-strike duplicate-call breaker.

    First occurrence: allow, strike_count = 0.
    First repeat inside the window: strike 1, still allow.
    Second repeat inside the window: strike 2, deny and trip the mandate.
    """
    window = int(mandate["duplicate_window_seconds"] or DEFAULT_DUPLICATE_WINDOW)
    trip_at = int(mandate["duplicate_strikes_to_trip"] or 2)
    row = conn.fetchone(
        "SELECT * FROM duplicate_state WHERE mandate_id = ? AND args_hash = ?",
        (mandate["id"], args_hash),
    )
    now = utcnow()
    now_s = isoformat(now)
    if row is None:
        conn.execute(
            "INSERT INTO duplicate_state(mandate_id, args_hash, strike_count, last_seen_at) VALUES (?, ?, 0, ?)",
            (mandate["id"], args_hash, now_s),
        )
        return None
    last = parse_iso(str(row["last_seen_at"]))
    if (now - last).total_seconds() > window:
        conn.execute(
            "UPDATE duplicate_state SET strike_count = 0, last_seen_at = ? WHERE mandate_id = ? AND args_hash = ?",
            (now_s, mandate["id"], args_hash),
        )
        return None
    strikes = int(row["strike_count"]) + 1
    conn.execute(
        "UPDATE duplicate_state SET strike_count = ?, last_seen_at = ? WHERE mandate_id = ? AND args_hash = ?",
        (strikes, now_s, mandate["id"], args_hash),
    )
    if strikes >= trip_at:
        conn.execute(
            """
            UPDATE mandates
            SET status = 'tripped', tripped_at = ?, trip_reason = 'duplicate_loop_breaker'
            WHERE id = ? AND status = 'active'
            """,
            (now_s, mandate["id"]),
        )
        append_ledger(
            conn,
            "trip",
            {
                "mandate_id": mandate["id"],
                "args_hash": args_hash,
                "strikes": strikes,
                "reason": "duplicate_loop_breaker",
            },
            mandate_id=mandate["id"],
        )
        hub.publish(
            {
                "type": "trip",
                "mandate_id": mandate["id"],
                "reason": "duplicate_loop_breaker",
                "strikes": strikes,
            }
        )
        return "duplicate_loop_breaker"
    return None


def settle(*, api_key_id: str, hold_id: str, settled_usd: Any) -> dict[str, Any]:
    try:
        settled_nano = parse_usd(settled_usd)
    except MoneyError as exc:
        raise EnforceError(400, "invalid_amount", str(exc)) from exc

    event: dict[str, Any] | None = None
    with transaction() as conn:
        _expire_holds(conn)
        hold = conn.fetchone("SELECT * FROM holds WHERE id = ?", (hold_id,))
        if hold is None:
            raise EnforceError(404, "hold_not_found", "hold not found")
        if hold["api_key_id"] != api_key_id:
            raise EnforceError(403, "hold_forbidden", "hold is not bound to this API key")
        if hold["status"] == "settled":
            return {
                "decision": "settled",
                "hold_id": hold_id,
                "settled_usd": format_usd(int(hold["settled_nano"] or 0)),
                "reason": "already_settled",
            }
        if hold["status"] != "pending":
            raise EnforceError(409, "hold_not_pending", f"hold is {hold['status']}")

        mandate = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (hold["mandate_id"],))
        if mandate is None:
            raise EnforceError(404, "mandate_not_found", "mandate not found")

        estimated = int(hold["estimated_nano"])
        extra = settled_nano - estimated
        if extra > 0:
            # Actual exceeded the estimate: reserve the delta if caps still allow, else fail closed.
            task = conn.fetchone(
                "SELECT * FROM tasks WHERE mandate_id = ? AND task_id = ?",
                (hold["mandate_id"], hold["task_id"]),
            )
            spent = int(task["spent_nano"]) if task else 0
            pending = int(task["pending_nano"]) if task else 0
            if spent + pending + extra > int(mandate["per_task_max_nano"]):
                raise EnforceError(409, "settle_exceeds_task_cap", "settled amount exceeds remaining task budget")
            if settled_nano > int(mandate["per_call_max_nano"]):
                raise EnforceError(409, "settle_exceeds_call_cap", "settled amount exceeds per-call cap")
            now = utcnow()
            for window in _windows(mandate["windows_json"]):
                used = _window_used(conn, mandate["id"], window["duration_seconds"], now)
                if used + extra > window["max_nano"]:
                    raise EnforceError(409, "settle_exceeds_window", f"settled amount exceeds {window['name']} window")
            conn.execute(
                "UPDATE tasks SET pending_nano = pending_nano + ? WHERE mandate_id = ? AND task_id = ?",
                (extra, hold["mandate_id"], hold["task_id"]),
            )
            estimated = settled_nano

        conn.execute(
            """
            UPDATE tasks
            SET pending_nano = CASE WHEN pending_nano >= ? THEN pending_nano - ? ELSE 0 END,
                spent_nano = spent_nano + ?
            WHERE mandate_id = ? AND task_id = ?
            """,
            (estimated, estimated, settled_nano, hold["mandate_id"], hold["task_id"]),
        )
        conn.execute(
            "UPDATE holds SET status = 'settled', settled_nano = ?, settled_at = ?, reason = 'settled' WHERE id = ?",
            (settled_nano, isoformat(), hold_id),
        )
        remaining = _remaining(conn, mandate, hold["task_id"])
        entry = append_ledger(
            conn,
            "settle",
            {
                "hold_id": hold_id,
                "mandate_id": hold["mandate_id"],
                "task_id": hold["task_id"],
                "estimated_usd": format_usd(int(hold["estimated_nano"])),
                "settled_usd": format_usd(settled_nano),
            },
            mandate_id=hold["mandate_id"],
            hold_id=hold_id,
        )
        _bump_usage(conn, "settle", settled_nano)
        result = {
            "decision": "settled",
            "hold_id": hold_id,
            "settled_usd": format_usd(settled_nano),
            "reason": "settled",
            "remaining": remaining,
            "mandate_id": hold["mandate_id"],
        }
        event = {
            "type": "settle",
            "hold_id": hold_id,
            "mandate_id": hold["mandate_id"],
            "settled_usd": format_usd(settled_nano),
            "remaining": remaining,
            "ledger_seq": entry["seq"],
            "entry_hash": entry["entry_hash"],
        }
    if event:
        hub.publish(event)
    return result


def release(*, api_key_id: str, hold_id: str, reason: str = "released") -> dict[str, Any]:
    event: dict[str, Any] | None = None
    with transaction() as conn:
        hold = conn.fetchone("SELECT * FROM holds WHERE id = ?", (hold_id,))
        if hold is None:
            raise EnforceError(404, "hold_not_found", "hold not found")
        if hold["api_key_id"] != api_key_id:
            raise EnforceError(403, "hold_forbidden", "hold is not bound to this API key")
        if hold["status"] == "released":
            return {"decision": "released", "hold_id": hold_id, "reason": "already_released"}
        if hold["status"] != "pending":
            raise EnforceError(409, "hold_not_pending", f"hold is {hold['status']}")
        _release_hold_row(conn, hold, reason=reason)
        mandate = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (hold["mandate_id"],))
        remaining = _remaining(conn, mandate, hold["task_id"]) if mandate else None
        result = {
            "decision": "released",
            "hold_id": hold_id,
            "reason": reason,
            "remaining": remaining,
            "mandate_id": hold["mandate_id"],
        }
        event = {
            "type": "release",
            "hold_id": hold_id,
            "mandate_id": hold["mandate_id"],
            "reason": reason,
            "remaining": remaining,
        }
    if event:
        hub.publish(event)
    return result


def create_api_key(name: str) -> dict[str, Any]:
    from .ids import new_api_key

    raw, prefix, key_hash = new_api_key()
    key_id = new_id("key")
    with transaction() as conn:
        conn.execute(
            """
            INSERT INTO api_keys(id, name, key_prefix, key_hash, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (key_id, name or "default", prefix, key_hash, isoformat()),
        )
        append_ledger(conn, "api_key_created", {"api_key_id": key_id, "name": name, "prefix": prefix})
    return {"id": key_id, "name": name or "default", "api_key": raw, "prefix": prefix, "created_at": isoformat()}


def list_api_keys() -> list[dict[str, Any]]:
    with reader() as conn:
        rows = conn.fetchall(
            "SELECT id, name, key_prefix, created_at, revoked_at, last_used_at FROM api_keys ORDER BY created_at DESC"
        )
    return [
        {
            "id": r["id"],
            "name": r["name"],
            "prefix": r["key_prefix"],
            "created_at": r["created_at"],
            "revoked_at": r["revoked_at"],
            "last_used_at": r["last_used_at"],
            "status": "revoked" if r["revoked_at"] else "active",
        }
        for r in rows
    ]


def revoke_api_key(key_id: str) -> dict[str, Any]:
    with transaction() as conn:
        row = conn.fetchone("SELECT * FROM api_keys WHERE id = ?", (key_id,))
        if row is None:
            raise EnforceError(404, "api_key_not_found", "API key not found")
        if row["revoked_at"]:
            return {"id": key_id, "status": "revoked"}
        conn.execute("UPDATE api_keys SET revoked_at = ? WHERE id = ?", (isoformat(), key_id))
        append_ledger(conn, "api_key_revoked", {"api_key_id": key_id})
    hub.publish({"type": "api_key_revoked", "api_key_id": key_id})
    return {"id": key_id, "status": "revoked"}


def lookup_api_key(raw: str) -> dict[str, Any] | None:
    from .ids import hash_secret

    digest = hash_secret(raw)
    with reader() as conn:
        row = conn.fetchone("SELECT * FROM api_keys WHERE key_hash = ?", (digest,))
        if row is None or row["revoked_at"]:
            return None
        return dict(row)


def _bounded_int(value: Any, default: int, minimum: int, maximum: int, field: str) -> int:
    if value is None or value == "":
        parsed = default
    else:
        try:
            parsed = int(value)
        except (TypeError, ValueError) as exc:
            raise EnforceError(400, "invalid_policy", f"{field} must be an integer") from exc
    if parsed < minimum or parsed > maximum:
        raise EnforceError(400, "invalid_policy", f"{field} must be between {minimum} and {maximum}")
    return parsed


def create_mandate(api_key_id: str, body: dict[str, Any]) -> dict[str, Any]:
    try:
        per_call = parse_usd(body.get("per_call_max_usd"))
        per_task = parse_usd(body.get("per_task_max_usd"))
    except MoneyError as exc:
        raise EnforceError(400, "invalid_amount", str(exc)) from exc
    if per_call <= 0 or per_task <= 0:
        raise EnforceError(400, "invalid_amount", "caps must be greater than zero")
    if per_task < per_call:
        raise EnforceError(400, "invalid_policy", "per_task_max_usd must be >= per_call_max_usd")

    windows_in = body.get("windows") or [
        {"name": "hourly", "duration_seconds": 3600, "max_usd": format_usd(per_task * 5)},
        {"name": "daily", "duration_seconds": 86400, "max_usd": format_usd(per_task * 20)},
        {"name": "monthly", "duration_seconds": 86400 * 30, "max_usd": format_usd(per_task * 100)},
    ]
    windows_store = []
    for window in windows_in:
        try:
            max_nano = parse_usd(window.get("max_usd"))
        except MoneyError as exc:
            raise EnforceError(400, "invalid_amount", str(exc)) from exc
        duration = int(window.get("duration_seconds") or 0)
        name = str(window.get("name") or "")
        if not name or duration <= 0 or max_nano <= 0:
            raise EnforceError(400, "invalid_policy", "each window needs name, duration_seconds, max_usd")
        windows_store.append({"name": name, "duration_seconds": duration, "max_usd": format_usd(max_nano)})

    allow = body.get("allow") or ["openai:*", "anthropic:*", "mcp:*", "card:issuing"]
    deny = body.get("deny") or []
    if not isinstance(allow, list) or not isinstance(deny, list):
        raise EnforceError(400, "invalid_policy", "allow and deny must be arrays of globs")

    mandate_id = new_id("bme")
    agent_id = str(body.get("agent_id") or "agent_default")
    name = str(body.get("name") or agent_id)
    expires_at = body.get("expires_at")
    if expires_at:
        parse_iso(str(expires_at))  # validate

    with transaction() as conn:
        key = conn.fetchone("SELECT * FROM api_keys WHERE id = ?", (api_key_id,))
        if key is None or key["revoked_at"]:
            raise EnforceError(404, "api_key_not_found", "API key not found")
        conn.execute(
            """
            INSERT INTO mandates(
              id, api_key_id, agent_id, name, currency, per_call_max_nano, per_task_max_nano,
              max_calls_per_task, max_calls_per_minute, duplicate_window_seconds, duplicate_strikes_to_trip,
              windows_json, allow_globs_json, deny_globs_json, expires_at, allow_open_ended, status, created_at
            ) VALUES (?, ?, ?, ?, 'USD', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
            """,
            (
                mandate_id,
                api_key_id,
                agent_id,
                name,
                per_call,
                per_task,
                _bounded_int(body.get("max_calls_per_task"), 50, 1, 10_000, "max_calls_per_task"),
                _bounded_int(body.get("max_calls_per_minute"), 30, 1, 100_000, "max_calls_per_minute"),
                _bounded_int(body.get("duplicate_window_seconds"), DEFAULT_DUPLICATE_WINDOW, 1, 3600, "duplicate_window_seconds"),
                _bounded_int(body.get("duplicate_strikes_to_trip"), 2, 1, 20, "duplicate_strikes_to_trip"),
                json.dumps(windows_store, separators=(",", ":")),
                json.dumps(allow, separators=(",", ":")),
                json.dumps(deny, separators=(",", ":")),
                expires_at,
                1 if body.get("allow_open_ended") else 0,
                isoformat(),
            ),
        )
        row = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,))
        public = _mandate_public(row)
        append_ledger(conn, "mandate_issued", public, mandate_id=mandate_id)
    hub.publish({"type": "mandate_issued", "mandate": public})
    return public


def list_mandates() -> list[dict[str, Any]]:
    with reader() as conn:
        rows = conn.fetchall("SELECT * FROM mandates ORDER BY created_at DESC")
        out = []
        for row in rows:
            item = _mandate_public(row)
            item["remaining"] = _remaining(conn, row, task_id="__overview__")
            totals = conn.fetchone(
                """
                SELECT COALESCE(SUM(spent_nano),0) AS spent, COALESCE(SUM(pending_nano),0) AS pending
                FROM tasks WHERE mandate_id = ?
                """,
                (row["id"],),
            )
            item["spent_usd"] = format_usd(int(totals["spent"] if totals else 0))
            item["pending_usd"] = format_usd(int(totals["pending"] if totals else 0))
            out.append(item)
        return out


def get_mandate(mandate_id: str) -> dict[str, Any]:
    with reader() as conn:
        row = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,))
        if row is None:
            raise EnforceError(404, "mandate_not_found", "mandate not found")
        item = _mandate_public(row)
        totals = conn.fetchone(
            """
            SELECT COALESCE(SUM(spent_nano),0) AS spent, COALESCE(SUM(pending_nano),0) AS pending
            FROM tasks WHERE mandate_id = ?
            """,
            (mandate_id,),
        )
        item["spent_usd"] = format_usd(int(totals["spent"] if totals else 0))
        item["pending_usd"] = format_usd(int(totals["pending"] if totals else 0))
        return item


def revoke_mandate(mandate_id: str, reason: str = "principal_revoke") -> dict[str, Any]:
    events: list[dict[str, Any]] = []
    with transaction() as conn:
        row = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,))
        if row is None:
            raise EnforceError(404, "mandate_not_found", "mandate not found")
        if row["status"] != "revoked":
            conn.execute(
                "UPDATE mandates SET status = 'revoked', revoked_at = ? WHERE id = ?",
                (isoformat(), mandate_id),
            )
            pending = conn.fetchall(
                "SELECT * FROM holds WHERE mandate_id = ? AND status = 'pending'",
                (mandate_id,),
            )
            for hold in pending:
                _release_hold_row(conn, hold, reason="mandate_revoked")
                events.append({"type": "release", "hold_id": hold["id"], "reason": "mandate_revoked"})
            append_ledger(
                conn,
                "revoke",
                {"mandate_id": mandate_id, "reason": reason},
                mandate_id=mandate_id,
            )
        public = _mandate_public(conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,)))
    hub.publish({"type": "revoke", "mandate_id": mandate_id, "reason": reason})
    for event in events:
        hub.publish(event)
    return public


def reset_mandate(mandate_id: str) -> dict[str, Any]:
    """Principal-only reset of a tripped circuit breaker. Agents cannot call this."""
    with transaction() as conn:
        row = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,))
        if row is None:
            raise EnforceError(404, "mandate_not_found", "mandate not found")
        if row["status"] == "revoked":
            raise EnforceError(409, "mandate_revoked", "revoked mandates cannot be reset")
        conn.execute(
            "UPDATE mandates SET status = 'active', tripped_at = NULL, trip_reason = NULL WHERE id = ?",
            (mandate_id,),
        )
        conn.execute("DELETE FROM duplicate_state WHERE mandate_id = ?", (mandate_id,))
        append_ledger(conn, "mandate_reset", {"mandate_id": mandate_id}, mandate_id=mandate_id)
        public = _mandate_public(conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,)))
    hub.publish({"type": "mandate_reset", "mandate_id": mandate_id})
    return public


def set_freeze(frozen: bool) -> dict[str, Any]:
    with transaction() as conn:
        set_meta(conn, FREEZE_KEY, "1" if frozen else "0")
        append_ledger(conn, "emergency_freeze" if frozen else "emergency_unfreeze", {"frozen": frozen})
        if frozen:
            pending = conn.fetchall("SELECT * FROM holds WHERE status = 'pending'")
            for hold in pending:
                _release_hold_row(conn, hold, reason="emergency_freeze")
    hub.publish({"type": "emergency_freeze" if frozen else "emergency_unfreeze", "frozen": frozen})
    return {"frozen": frozen}


def freeze_status() -> dict[str, Any]:
    with reader() as conn:
        frozen = get_meta(conn, FREEZE_KEY) == "1"
        verify = None
    from .ledger import verify_chain

    with reader() as conn:
        verify = verify_chain(conn)
        frozen = get_meta(conn, FREEZE_KEY) == "1"
    return {"frozen": frozen, "ledger": verify}


def bind_card(card_id: str, mandate_id: str) -> dict[str, Any]:
    with transaction() as conn:
        mandate = conn.fetchone("SELECT * FROM mandates WHERE id = ?", (mandate_id,))
        if mandate is None:
            raise EnforceError(404, "mandate_not_found", "mandate not found")
        conn.execute(
            """
            INSERT INTO stripe_cards(card_id, mandate_id, created_at) VALUES (?, ?, ?)
            ON CONFLICT(card_id) DO UPDATE SET mandate_id = excluded.mandate_id
            """,
            (card_id, mandate_id, isoformat()),
        )
        append_ledger(conn, "card_bound", {"card_id": card_id, "mandate_id": mandate_id}, mandate_id=mandate_id)
    return {"card_id": card_id, "mandate_id": mandate_id}


def mandate_for_card(card_id: str) -> dict[str, Any] | None:
    with reader() as conn:
        row = conn.fetchone(
            """
            SELECT m.* FROM stripe_cards c
            JOIN mandates m ON m.id = c.mandate_id
            WHERE c.card_id = ?
            """,
            (card_id,),
        )
        return dict(row) if row else None


def usage_summary() -> dict[str, Any]:
    with reader() as conn:
        days = conn.fetchall("SELECT * FROM usage_counters ORDER BY day DESC LIMIT 31")
        totals = conn.fetchone(
            """
            SELECT
              COALESCE(SUM(authorize_count),0) AS authorize_count,
              COALESCE(SUM(allow_count),0) AS allow_count,
              COALESCE(SUM(deny_count),0) AS deny_count,
              COALESCE(SUM(settle_count),0) AS settle_count,
              COALESCE(SUM(settled_nano),0) AS settled_nano
            FROM usage_counters
            """
        )
        holds = conn.fetchall(
            "SELECT status, COUNT(*) AS n FROM holds GROUP BY status"
        )
    return {
        "totals": {
            "authorize_count": int(totals["authorize_count"] if totals else 0),
            "allow_count": int(totals["allow_count"] if totals else 0),
            "deny_count": int(totals["deny_count"] if totals else 0),
            "settle_count": int(totals["settle_count"] if totals else 0),
            "settled_usd": format_usd(int(totals["settled_nano"] if totals else 0)),
        },
        "days": [
            {
                "day": d["day"],
                "authorize_count": int(d["authorize_count"]),
                "allow_count": int(d["allow_count"]),
                "deny_count": int(d["deny_count"]),
                "settle_count": int(d["settle_count"]),
                "settled_usd": format_usd(int(d["settled_nano"])),
            }
            for d in days
        ],
        "holds": {h["status"]: int(h["n"]) for h in holds},
    }


def recent_holds(limit: int = 50) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 200))
    with reader() as conn:
        rows = conn.fetchall("SELECT * FROM holds ORDER BY created_at DESC LIMIT ?", (limit,))
    out = []
    for row in rows:
        out.append(
            {
                "id": row["id"],
                "mandate_id": row["mandate_id"],
                "task_id": row["task_id"],
                "estimated_usd": format_usd(int(row["estimated_nano"])),
                "settled_usd": format_usd(int(row["settled_nano"])) if row["settled_nano"] is not None else None,
                "venue": row["venue"],
                "args_hash": row["args_hash"],
                "status": row["status"],
                "decision": row["decision"],
                "reason": row["reason"],
                "created_at": row["created_at"],
                "expires_at": row["expires_at"],
            }
        )
    return out


_DEMO_RAW_KEY: str | None = None


def ensure_demo_workspace() -> dict[str, Any]:
    """Create a demo API key + mandate on first boot so the console is usable immediately.

    The raw demo key lives only in process memory. SQLite stores the SHA-256 hash
    and a short display prefix. Production mode never seeds a demo workspace.
    """
    from .ids import new_api_key
    from .runtime import production_mode

    global _DEMO_RAW_KEY
    if production_mode():
        return {
            "api_key_id": "",
            "api_key": "",
            "mandate_id": "",
            "prefix": "",
            "created": False,
        }

    with transaction() as conn:
        existing = get_meta(conn, "demo_api_key_id")
        mandate_id = get_meta(conn, "demo_mandate_id")
        if existing and _DEMO_RAW_KEY and mandate_id:
            key = conn.fetchone("SELECT * FROM api_keys WHERE id = ?", (existing,))
            return {
                "api_key_id": existing,
                "api_key": _DEMO_RAW_KEY,
                "mandate_id": mandate_id,
                "prefix": key["key_prefix"] if key else None,
                "created": False,
            }
        if existing:
            conn.execute(
                "UPDATE api_keys SET revoked_at = ? WHERE id = ? AND revoked_at IS NULL",
                (isoformat(), existing),
            )
        raw, prefix, key_hash = new_api_key()
        key_id = new_id("key")
        conn.execute(
            "INSERT INTO api_keys(id, name, key_prefix, key_hash, created_at) VALUES (?, ?, ?, ?, ?)",
            (key_id, "Demo developer key", prefix, key_hash, isoformat()),
        )
        set_meta(conn, "demo_api_key_id", key_id)
        # Never persist the raw secret. Drop any legacy plaintext demo key.
        conn.execute("DELETE FROM meta WHERE key = ?", ("demo_api_key_raw",))
        _DEMO_RAW_KEY = raw
        append_ledger(conn, "api_key_created", {"api_key_id": key_id, "name": "Demo developer key", "prefix": prefix})

    mandate = create_mandate(
        key_id,
        {
            "name": "Demo agent envelope",
            "agent_id": "agent_demo",
            "per_call_max_usd": "0.25",
            "per_task_max_usd": "1.00",
            "max_calls_per_task": 25,
            "max_calls_per_minute": 40,
            "duplicate_window_seconds": 20,
            "windows": [
                {"name": "hourly", "duration_seconds": 3600, "max_usd": "5.00"},
                {"name": "daily", "duration_seconds": 86400, "max_usd": "20.00"},
                {"name": "monthly", "duration_seconds": 2592000, "max_usd": "100.00"},
            ],
            "allow": ["openai:*", "anthropic:*", "mcp:*", "card:issuing", "stress:*"],
            "deny": ["openai:gpt-4-unrestricted"],
        },
    )
    with transaction() as conn:
        set_meta(conn, "demo_mandate_id", mandate["id"])
        bind_exists = conn.fetchone("SELECT card_id FROM stripe_cards WHERE card_id = ?", ("ic_demo_card",))
        if not bind_exists:
            conn.execute(
                "INSERT INTO stripe_cards(card_id, mandate_id, created_at) VALUES (?, ?, ?)",
                ("ic_demo_card", mandate["id"], isoformat()),
            )
    return {
        "api_key_id": key_id,
        "api_key": raw,
        "mandate_id": mandate["id"],
        "prefix": prefix,
        "created": True,
        "mandate": mandate,
    }
