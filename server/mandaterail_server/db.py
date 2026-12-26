"""SQLite WAL (default) or Postgres when DATABASE_URL is set.

All writes that touch spend state run inside a serialized transaction:
SQLite BEGIN IMMEDIATE, Postgres BEGIN + pg_advisory_xact_lock.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Sequence

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
ADVISORY_LOCK_KEY = 7272741

_init_lock = threading.Lock()
_initialized_for: str | None = None
_local = threading.local()
_generation = 0


def _database_url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def _sqlite_path() -> str:
    env = (os.environ.get("MANDATERAIL_DB") or "").strip()
    if env:
        return env
    data_dir = Path(__file__).resolve().parent.parent / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return str(data_dir / "mandaterail.db")


def is_postgres() -> bool:
    url = _database_url()
    return url.startswith("postgres://") or url.startswith("postgresql://")


def _adapt_sql(sql: str) -> str:
    if is_postgres():
        return sql.replace("?", "%s")
    return sql


class Connection:
    def __init__(self, raw: Any, postgres: bool):
        self.raw = raw
        self.postgres = postgres

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        adapted = _adapt_sql(sql)
        if self.postgres:
            cur = self.raw.cursor()
            cur.execute(adapted, tuple(params))
            return cur
        return self.raw.execute(adapted, tuple(params))

    def executemany(self, sql: str, seq: Sequence[Sequence[Any]]) -> Any:
        adapted = _adapt_sql(sql)
        if self.postgres:
            cur = self.raw.cursor()
            cur.executemany(adapted, [tuple(p) for p in seq])
            return cur
        return self.raw.executemany(adapted, seq)

    def fetchone(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return None
        return _row_to_dict(row)

    def fetchall(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cur = self.execute(sql, params)
        return [_row_to_dict(r) for r in cur.fetchall()]

    def executescript(self, script: str) -> None:
        if self.postgres:
            for statement in _split_sql(script):
                self.execute(statement)
        else:
            self.raw.executescript(script)


def _row_to_dict(row: Any) -> dict[str, Any]:
    if isinstance(row, dict):
        return row
    if hasattr(row, "keys"):
        return {k: row[k] for k in row.keys()}
    return dict(row)


def _split_sql(script: str) -> list[str]:
    statements: list[str] = []
    buf: list[str] = []
    for line in script.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") or not stripped:
            continue
        buf.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(buf).rstrip().rstrip(";"))
            buf = []
    if buf:
        statements.append("\n".join(buf))
    return [s for s in statements if s.strip()]


def _connect_sqlite() -> sqlite3.Connection:
    path = _sqlite_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10.0, isolation_level=None, check_same_thread=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=10000")
    conn.execute("PRAGMA temp_store=MEMORY")
    return conn


def _connect_postgres() -> Any:
    import psycopg
    from psycopg.rows import dict_row

    url = _database_url()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    conn = psycopg.connect(url, row_factory=dict_row, autocommit=True)
    return conn


def connect() -> Connection:
    """Return a thread-local connection so authorize stays well under 50ms."""
    target = _database_url() if is_postgres() else _sqlite_path()
    cached = getattr(_local, "cached", None)
    if cached and cached[0] == target and cached[1] == _generation:
        return cached[2]
    if cached:
        try:
            cached[2].raw.close()
        except Exception:
            pass
    raw = _connect_postgres() if is_postgres() else _connect_sqlite()
    wrapped = Connection(raw, postgres=is_postgres())
    _local.cached = (target, _generation, wrapped)
    return wrapped


def init_db() -> None:
    global _initialized_for
    target = _database_url() if is_postgres() else _sqlite_path()
    with _init_lock:
        if _initialized_for == target:
            return
        schema = SCHEMA_PATH.read_text(encoding="utf-8")
        raw = _connect_postgres() if is_postgres() else _connect_sqlite()
        conn = Connection(raw, postgres=is_postgres())
        try:
            if conn.postgres:
                conn.execute("BEGIN")
                try:
                    conn.execute("SELECT pg_advisory_xact_lock(?)", (ADVISORY_LOCK_KEY,))
                    conn.executescript(schema)
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            else:
                conn.executescript(schema)
            _initialized_for = target
        finally:
            conn.raw.close()


def reset_init_flag() -> None:
    """Used by tests that point MANDATERAIL_DB at a fresh file."""
    global _initialized_for, _generation
    with _init_lock:
        _initialized_for = None
        _generation += 1
        cached = getattr(_local, "cached", None)
        if cached:
            try:
                cached[2].raw.close()
            except Exception:
                pass
            _local.cached = None


@contextmanager
def transaction() -> Iterator[Connection]:
    """Serialized write transaction. Concurrent authorize calls cannot race."""
    init_db()
    conn = connect()
    if conn.postgres:
        conn.execute("BEGIN")
        conn.execute("SELECT pg_advisory_xact_lock(?)", (ADVISORY_LOCK_KEY,))
    else:
        conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


@contextmanager
def reader() -> Iterator[Connection]:
    init_db()
    conn = connect()
    yield conn


def get_meta(conn: Connection, key: str) -> str | None:
    row = conn.fetchone("SELECT value FROM meta WHERE key = ?", (key,))
    return None if row is None else str(row["value"])


def set_meta(conn: Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
