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
CREATE INDEX IF NOT EXISTS runs_active_owner ON runs(owner) WHERE status='running';
CREATE INDEX IF NOT EXISTS runs_pool_owner ON runs(owner,target,status,created);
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

CREATE TABLE IF NOT EXISTS resources (
    revision TEXT PRIMARY KEY,
    resource_id TEXT NOT NULL,
    version INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('prompt','skill')),
    name TEXT NOT NULL,
    body TEXT NOT NULL,
    archived INTEGER NOT NULL DEFAULT 0,
    author TEXT NOT NULL,
    UNIQUE(resource_id,version)
);
INSERT OR IGNORE INTO resources VALUES
 ('prompt-evidence-v1','prompt-evidence',1,'prompt','Evidence brief','Explain the objective, deliverable, and evidence. Identify anything that still needs verification.',0,'Flywheel'),
 ('skill-review-v1','skill-review',1,'skill','Review checklist','Check the proposed change against its acceptance criteria. Cite the supporting evidence and call out gaps.',0,'Flywheel');

-- Keep private run provenance out of the workspace-wide resource catalogue.
CREATE TABLE IF NOT EXISTS resource_review_sources (
    revision TEXT PRIMARY KEY REFERENCES resources(revision),
    run_id TEXT NOT NULL REFERENCES runs(id),
    event_index INTEGER NOT NULL
);

-- Feedback is staged in the same transaction as the run transition. Only rows
-- from completed runs are eligible for delivery to the memory service.
CREATE TABLE IF NOT EXISTS workflow_memory_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id),
    owner TEXT NOT NULL,
    workflow TEXT NOT NULL,
    step INTEGER NOT NULL,
    attempt INTEGER NOT NULL,
    gate INTEGER NOT NULL,
    kind TEXT NOT NULL,
    note TEXT NOT NULL,
    occurred INTEGER NOT NULL,
    UNIQUE(run_id, attempt, gate, kind)
);

CREATE TABLE IF NOT EXISTS build_memory_evidence (
    operation TEXT PRIMARY KEY,
    head TEXT NOT NULL,
    evidence TEXT NOT NULL
);

-- Committed in the same transaction as the named reviewer's final approval.
CREATE TABLE IF NOT EXISTS coding_signoffs (
    run TEXT PRIMARY KEY REFERENCES runs(id),
    attempt INTEGER NOT NULL,
    ordinal INTEGER NOT NULL,
    evidence_id TEXT,
    reviewer TEXT NOT NULL
);
