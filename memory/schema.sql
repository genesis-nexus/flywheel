CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS fw_memory_lessons (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    workspace text NOT NULL, owner text NOT NULL, workflow text NOT NULL, step integer NOT NULL,
    fingerprint text NOT NULL, note text NOT NULL, source_run text NOT NULL, last_seen bigint NOT NULL,
    observations integer NOT NULL DEFAULT 0, retired boolean NOT NULL DEFAULT false,
    embedding vector, model_space text, retry_at timestamptz NOT NULL DEFAULT '-infinity',
    UNIQUE (workspace,owner,workflow,step,fingerprint)
);
CREATE INDEX IF NOT EXISTS fw_memory_scope ON fw_memory_lessons(workspace,owner,workflow,step,last_seen DESC) WHERE NOT retired;
CREATE TABLE IF NOT EXISTS fw_memory_evidence (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    lesson bigint NOT NULL REFERENCES fw_memory_lessons(id),
    workspace text NOT NULL, run_id text NOT NULL, attempt integer NOT NULL, gate integer NOT NULL,
    kind text NOT NULL, verbatim text NOT NULL, occurred bigint NOT NULL,
    UNIQUE (workspace,run_id,attempt,gate,kind)
);
CREATE INDEX IF NOT EXISTS fw_memory_sources ON fw_memory_evidence(lesson,id DESC);
ALTER TABLE fw_memory_evidence ADD COLUMN IF NOT EXISTS build jsonb;
