"""SHA-256 hash-chained, tamper-evident audit ledger."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from .clock import isoformat
from .db import Connection

GENESIS_HASH = "0" * 64


def canonical_json(payload: Any) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def compute_entry_hash(
    prev_hash: str,
    seq: int,
    ts: str,
    event_type: str,
    payload_json: str,
) -> str:
    material = f"{prev_hash}|{seq}|{ts}|{event_type}|{payload_json}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def append_ledger(
    conn: Connection,
    event_type: str,
    payload: dict[str, Any],
    mandate_id: str | None = None,
    hold_id: str | None = None,
) -> dict[str, Any]:
    last = conn.fetchone("SELECT seq, entry_hash FROM ledger ORDER BY seq DESC LIMIT 1")
    if last is None:
        seq = 1
        prev_hash = GENESIS_HASH
    else:
        seq = int(last["seq"]) + 1
        prev_hash = str(last["entry_hash"])
    ts = isoformat()
    payload_json = canonical_json(payload)
    entry_hash = compute_entry_hash(prev_hash, seq, ts, event_type, payload_json)
    conn.execute(
        """
        INSERT INTO ledger(seq, ts, event_type, mandate_id, hold_id, payload_json, prev_hash, entry_hash)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (seq, ts, event_type, mandate_id, hold_id, payload_json, prev_hash, entry_hash),
    )
    return {
        "seq": seq,
        "ts": ts,
        "event_type": event_type,
        "mandate_id": mandate_id,
        "hold_id": hold_id,
        "payload": payload,
        "prev_hash": prev_hash,
        "entry_hash": entry_hash,
    }


def verify_chain(conn: Connection) -> dict[str, Any]:
    rows = conn.fetchall("SELECT * FROM ledger ORDER BY seq ASC")
    prev_hash = GENESIS_HASH
    expected_seq = 1
    for row in rows:
        seq = int(row["seq"])
        if seq != expected_seq:
            return {
                "ok": False,
                "entries": len(rows),
                "broken_at": seq,
                "reason": "sequence_gap",
                "head_hash": prev_hash,
            }
        if str(row["prev_hash"]) != prev_hash:
            return {
                "ok": False,
                "entries": len(rows),
                "broken_at": seq,
                "reason": "prev_hash_mismatch",
                "head_hash": prev_hash,
            }
        recomputed = compute_entry_hash(
            str(row["prev_hash"]),
            seq,
            str(row["ts"]),
            str(row["event_type"]),
            str(row["payload_json"]),
        )
        if recomputed != str(row["entry_hash"]):
            return {
                "ok": False,
                "entries": len(rows),
                "broken_at": seq,
                "reason": "entry_hash_mismatch",
                "head_hash": prev_hash,
            }
        prev_hash = str(row["entry_hash"])
        expected_seq += 1
    return {
        "ok": True,
        "entries": len(rows),
        "broken_at": None,
        "reason": "chain_intact",
        "head_hash": prev_hash if rows else GENESIS_HASH,
    }


def list_ledger(
    conn: Connection,
    limit: int = 100,
    mandate_id: str | None = None,
    api_key_id: str | None = None,
) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 500))
    if api_key_id and mandate_id:
        rows = conn.fetchall(
            """
            SELECT ledger.* FROM ledger
            JOIN mandates ON mandates.id = ledger.mandate_id
            WHERE ledger.mandate_id = ? AND mandates.api_key_id = ?
            ORDER BY ledger.seq DESC LIMIT ?
            """,
            (mandate_id, api_key_id, limit),
        )
    elif api_key_id:
        rows = conn.fetchall(
            """
            SELECT ledger.* FROM ledger
            JOIN mandates ON mandates.id = ledger.mandate_id
            WHERE mandates.api_key_id = ?
            ORDER BY ledger.seq DESC LIMIT ?
            """,
            (api_key_id, limit),
        )
    elif mandate_id:
        rows = conn.fetchall(
            "SELECT * FROM ledger WHERE mandate_id = ? ORDER BY seq DESC LIMIT ?",
            (mandate_id, limit),
        )
    else:
        rows = conn.fetchall("SELECT * FROM ledger ORDER BY seq DESC LIMIT ?", (limit,))
    out = []
    for row in rows:
        item = dict(row)
        item["payload"] = json.loads(item.pop("payload_json"))
        out.append(item)
    return out
