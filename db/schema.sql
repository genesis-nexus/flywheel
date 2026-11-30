PRAGMA journal_mode=WAL;
PRAGMA busy_timeout=5000;
CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY,
    definition TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    reviewer TEXT NOT NULL,
    target TEXT NOT NULL,
    status TEXT NOT NULL,
    created INTEGER NOT NULL,
    committed INTEGER NOT NULL CHECK(committed >= 0),
    snapshot TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS runs_queue ON runs(target,status,created);
CREATE INDEX IF NOT EXISTS runs_owner ON runs(owner);
CREATE INDEX IF NOT EXISTS runs_reviewer ON runs(reviewer);
