PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS skills (
  name TEXT PRIMARY KEY,
  purpose TEXT NOT NULL DEFAULT '',
  path TEXT NOT NULL,
  checksum TEXT NOT NULL,
  agent_compatibility TEXT NOT NULL DEFAULT 'portable',
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS proposals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dedup_key TEXT NOT NULL UNIQUE,
  title TEXT NOT NULL,
  status TEXT NOT NULL,
  path TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  run_key TEXT NOT NULL UNIQUE,
  path TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'recorded',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
  path TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  checksum TEXT NOT NULL,
  content TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS recall_audit (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  task_key TEXT NOT NULL,
  query_redacted TEXT NOT NULL,
  backend TEXT NOT NULL,
  hit_count INTEGER NOT NULL DEFAULT 0,
  coverage_gap TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  thread_id TEXT PRIMARY KEY,
  workspace TEXT NOT NULL DEFAULT '',
  started_at REAL NOT NULL,
  ended_at REAL,
  status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS turns (
  turn_id TEXT PRIMARY KEY,
  thread_id TEXT NOT NULL,
  task_key TEXT NOT NULL DEFAULT '',
  query_redacted TEXT NOT NULL DEFAULT '',
  simple INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'active',
  stop_attempts INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  FOREIGN KEY(thread_id) REFERENCES sessions(thread_id)
);

CREATE TABLE IF NOT EXISTS recalls (
  event_id TEXT PRIMARY KEY,
  thread_id TEXT NOT NULL,
  turn_id TEXT NOT NULL,
  task_key TEXT NOT NULL DEFAULT '',
  query_redacted TEXT NOT NULL DEFAULT '',
  backend TEXT NOT NULL,
  scope TEXT NOT NULL,
  coverage_gap TEXT NOT NULL DEFAULT '',
  latency_ms INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  FOREIGN KEY(thread_id) REFERENCES sessions(thread_id),
  FOREIGN KEY(turn_id) REFERENCES turns(turn_id)
);

CREATE TABLE IF NOT EXISTS recall_candidates (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  selected INTEGER NOT NULL DEFAULT 0,
  uri TEXT NOT NULL DEFAULT '',
  score REAL NOT NULL DEFAULT 0,
  title TEXT NOT NULL DEFAULT '',
  abstract_redacted TEXT NOT NULL DEFAULT '',
  FOREIGN KEY(event_id) REFERENCES recalls(event_id)
);

CREATE TABLE IF NOT EXISTS hydrations (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL,
  ordinal INTEGER NOT NULL,
  canonical_path TEXT NOT NULL,
  section_sha256 TEXT NOT NULL,
  FOREIGN KEY(event_id) REFERENCES recalls(event_id)
);

CREATE TABLE IF NOT EXISTS distillations (
  receipt_id TEXT PRIMARY KEY,
  thread_id TEXT NOT NULL,
  turn_id TEXT NOT NULL,
  project TEXT NOT NULL DEFAULT '',
  topic TEXT NOT NULL DEFAULT '',
  target_file TEXT NOT NULL DEFAULT '',
  outcome TEXT NOT NULL,
  proposal_path TEXT,
  evidence_redacted TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL,
  FOREIGN KEY(thread_id) REFERENCES sessions(thread_id),
  FOREIGN KEY(turn_id) REFERENCES turns(turn_id)
);

CREATE TABLE IF NOT EXISTS session_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  thread_id TEXT NOT NULL,
  agent TEXT NOT NULL,
  event TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT '',
  content_redacted TEXT NOT NULL DEFAULT '',
  created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_turns_thread_status
  ON turns(thread_id, status, updated_at);
CREATE INDEX IF NOT EXISTS idx_recalls_thread_turn
  ON recalls(thread_id, turn_id);
CREATE INDEX IF NOT EXISTS idx_candidates_event
  ON recall_candidates(event_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_hydrations_event
  ON hydrations(event_id, ordinal);
CREATE INDEX IF NOT EXISTS idx_distillations_thread_turn
  ON distillations(thread_id, turn_id);
