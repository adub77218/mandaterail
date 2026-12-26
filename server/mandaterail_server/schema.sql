-- Postgres-compatible schema. SQLite uses the same types (TEXT, INTEGER).
-- Money is stored exclusively as integer nanodollars. Never REAL/FLOAT.

CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS api_keys (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  key_prefix TEXT NOT NULL,
  key_hash TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL,
  revoked_at TEXT,
  last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS mandates (
  id TEXT PRIMARY KEY,
  api_key_id TEXT NOT NULL,
  agent_id TEXT NOT NULL,
  name TEXT NOT NULL,
  currency TEXT NOT NULL DEFAULT 'USD',
  per_call_max_nano INTEGER NOT NULL,
  per_task_max_nano INTEGER NOT NULL,
  max_calls_per_task INTEGER NOT NULL,
  max_calls_per_minute INTEGER NOT NULL,
  duplicate_window_seconds INTEGER NOT NULL,
  duplicate_strikes_to_trip INTEGER NOT NULL DEFAULT 2,
  windows_json TEXT NOT NULL,
  allow_globs_json TEXT NOT NULL,
  deny_globs_json TEXT NOT NULL,
  expires_at TEXT,
  allow_open_ended INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  created_at TEXT NOT NULL,
  revoked_at TEXT,
  tripped_at TEXT,
  trip_reason TEXT,
  FOREIGN KEY (api_key_id) REFERENCES api_keys(id)
);

CREATE TABLE IF NOT EXISTS tasks (
  mandate_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  spent_nano INTEGER NOT NULL DEFAULT 0,
  pending_nano INTEGER NOT NULL DEFAULT 0,
  call_count INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  PRIMARY KEY (mandate_id, task_id)
);

CREATE TABLE IF NOT EXISTS holds (
  id TEXT PRIMARY KEY,
  mandate_id TEXT NOT NULL,
  api_key_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  estimated_nano INTEGER NOT NULL,
  settled_nano INTEGER,
  venue TEXT NOT NULL,
  args_hash TEXT NOT NULL,
  idempotency_key TEXT,
  status TEXT NOT NULL,
  decision TEXT NOT NULL,
  reason TEXT NOT NULL,
  remaining_json TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  settled_at TEXT,
  released_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS holds_idempotency
  ON holds(mandate_id, idempotency_key)
  WHERE idempotency_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS holds_mandate_status ON holds(mandate_id, status);
CREATE INDEX IF NOT EXISTS holds_expires ON holds(status, expires_at);

CREATE TABLE IF NOT EXISTS call_events (
  id TEXT PRIMARY KEY,
  mandate_id TEXT NOT NULL,
  task_id TEXT NOT NULL,
  venue TEXT NOT NULL,
  args_hash TEXT NOT NULL,
  decision TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS call_events_mandate_ts ON call_events(mandate_id, created_at);

CREATE TABLE IF NOT EXISTS duplicate_state (
  mandate_id TEXT NOT NULL,
  args_hash TEXT NOT NULL,
  strike_count INTEGER NOT NULL,
  last_seen_at TEXT NOT NULL,
  PRIMARY KEY (mandate_id, args_hash)
);

CREATE TABLE IF NOT EXISTS ledger (
  seq INTEGER PRIMARY KEY,
  ts TEXT NOT NULL,
  event_type TEXT NOT NULL,
  mandate_id TEXT,
  hold_id TEXT,
  payload_json TEXT NOT NULL,
  prev_hash TEXT NOT NULL,
  entry_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stripe_cards (
  card_id TEXT PRIMARY KEY,
  mandate_id TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS billing_events (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_counters (
  day TEXT PRIMARY KEY,
  authorize_count INTEGER NOT NULL DEFAULT 0,
  allow_count INTEGER NOT NULL DEFAULT 0,
  deny_count INTEGER NOT NULL DEFAULT 0,
  settle_count INTEGER NOT NULL DEFAULT 0,
  settled_nano INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS mandates_api_key ON mandates(api_key_id);
CREATE INDEX IF NOT EXISTS ledger_mandate ON ledger(mandate_id, seq);
