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

CREATE TABLE IF NOT EXISTS outcomes (
    id INTEGER PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES runs(id),
    ordinal INTEGER NOT NULL,
    repository TEXT NOT NULL,
    pr_number INTEGER,
    label TEXT NOT NULL,
    url TEXT,
    workflow TEXT NOT NULL,
    step TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    produced_at INTEGER NOT NULL,
    UNIQUE(run_id, ordinal)
);
CREATE INDEX IF NOT EXISTS outcomes_repo_pr ON outcomes(repository, pr_number, produced_at DESC);
CREATE INDEX IF NOT EXISTS outcomes_recent ON outcomes(produced_at DESC, id DESC);
