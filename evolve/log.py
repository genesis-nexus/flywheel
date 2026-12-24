"""Persist evolve jobs and candidates without running the search.

In v0 a candidate has at most one parent ordinal; crossover would need a
schema change to record multiple parents.
"""

from collections.abc import Sequence
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import time
from uuid import uuid4


class LogError(ValueError):
    """A job or candidate write violated a log rule."""


_SCORED = ("accepted", "rejected", "gate_failed")
_UNSCORED = ("out_of_scope", "error")
_STOP_REASONS = ("budget", "no_improvement", "drift", "pause", "error")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS evolve_jobs (
    id TEXT PRIMARY KEY NOT NULL,
    created_at REAL NOT NULL,
    finished_at REAL,
    stop_reason TEXT,
    repository TEXT NOT NULL,
    base_revision TEXT NOT NULL,
    program TEXT NOT NULL,
    unit TEXT NOT NULL,
    evaluator_digest TEXT NOT NULL,
    spec_json TEXT NOT NULL,
    budget_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evolve_candidates (
    job TEXT NOT NULL REFERENCES evolve_jobs(id),
    ordinal INTEGER NOT NULL,
    parent INTEGER,
    score REAL,
    scores_json TEXT NOT NULL,
    cases_json TEXT NOT NULL,
    status TEXT NOT NULL,
    block_before TEXT NOT NULL,
    block_after TEXT NOT NULL,
    block_hash TEXT NOT NULL,
    patch_hash TEXT NOT NULL,
    model_calls INTEGER NOT NULL,
    prompt_tokens INTEGER NOT NULL,
    completion_tokens INTEGER NOT NULL,
    wall_seconds REAL NOT NULL,
    note TEXT,
    created_at REAL NOT NULL,
    PRIMARY KEY (job, ordinal)
);
"""


class Job:
    """A job's writer and reader. Call close() when done with the handle."""

    def __init__(self, connection, job_id, *, clock=time.time):
        self._db = connection
        self._clock = clock
        self.id = job_id

    def candidate(
        self, *, parent: int | None, status: str,
        block_before: str, block_after: str, patch: str,
        score: float | None = None, scores: Sequence[float] = (), cases: Sequence[dict] = (),
        model_calls: int = 0, prompt_tokens: int = 0, completion_tokens: int = 0,
        wall_seconds: float = 0.0, note: str | None = None,
    ) -> int:
        """Commit one candidate and return its job-local ordinal.

        The block_before and block_after columns hold marked regions with their
        marker lines, in file order, separated by one blank line. The block_hash
        covers block_after as stored, including malformed proposals.
        """
        if status in _SCORED:
            try:
                if type(score) not in (int, float) or not math.isfinite(score):
                    raise ValueError
                score = float(score)
            except (ValueError, OverflowError) as exc:
                raise LogError(f"status {status!r} requires a finite score") from exc
        elif status in _UNSCORED:
            if score is not None:
                raise LogError(f"status {status!r} requires a null score")
        else:
            raise LogError(f"unknown candidate status {status!r}")

        payload = (
            parent, score, json.dumps(list(scores)), json.dumps(list(cases)), status,
            block_before, block_after, sha256(block_after.encode("utf-8")).hexdigest(),
            sha256(patch.encode("utf-8")).hexdigest(), model_calls, prompt_tokens,
            completion_tokens, wall_seconds, note, self._clock(),
        )
        with self._db:
            # Hold the write lock from the ordinal lookup through the insert.
            self._db.execute("BEGIN IMMEDIATE")
            if self._db.execute("SELECT 1 FROM evolve_jobs WHERE id = ?", (self.id,)).fetchone() is None:
                raise LogError(f"job {self.id!r} does not exist")
            ordinal = self._db.execute(
                "SELECT COALESCE(MAX(ordinal), 0) + 1 FROM evolve_candidates WHERE job = ?",
                (self.id,),
            ).fetchone()[0]
            self._db.execute(
                """INSERT INTO evolve_candidates (
                    job, ordinal, parent, score, scores_json, cases_json, status,
                    block_before, block_after, block_hash, patch_hash, model_calls,
                    prompt_tokens, completion_tokens, wall_seconds, note, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (self.id, ordinal, *payload),
            )
        return ordinal

    def finish(self, stop_reason: str) -> None:
        """Commit the stop reason and finish timestamp once."""
        if stop_reason not in _STOP_REASONS:
            raise LogError(f"invalid stop_reason {stop_reason!r}")
        with self._db:
            updated = self._db.execute(
                """UPDATE evolve_jobs SET finished_at = ?, stop_reason = ?
                   WHERE id = ? AND finished_at IS NULL""",
                (self._clock(), stop_reason, self.id),
            )
            if not updated.rowcount:
                if self._db.execute("SELECT 1 FROM evolve_jobs WHERE id = ?", (self.id,)).fetchone() is None:
                    raise LogError(f"job {self.id!r} does not exist")
                raise LogError(f"job {self.id!r} is already finished")

    def best(self) -> dict | None:
        """Return the best accepted row, breaking ties by earliest ordinal."""
        row = self._db.execute(
            """SELECT * FROM evolve_candidates WHERE job = ? AND status = 'accepted'
               ORDER BY score DESC, ordinal LIMIT 1""",
            (self.id,),
        ).fetchone()
        return dict(row) if row is not None else None

    def rows(self) -> list[dict]:
        """Return all candidate rows in ordinal order, with JSON columns intact."""
        return [dict(row) for row in self._db.execute(
            "SELECT * FROM evolve_candidates WHERE job = ? ORDER BY ordinal", (self.id,),
        )]

    def close(self) -> None:
        """Release the connection; all successful writes are already committed."""
        self._db.close()


def open_job(path, spec, *, evaluator_digest, job_id=None, now=None) -> Job:
    """Start a job with the caller's digest from evaluator.integrity(spec).

    A numeric now overrides created_at; a callable now supplies all timestamps.
    """
    clock = now if callable(now) else time.time
    created_at = clock() if now is None or callable(now) else now
    job_id = uuid4().hex if job_id is None else job_id
    db = sqlite3.connect(Path(path).absolute())
    try:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA journal_mode = WAL").fetchone()[0] != "wal":
            raise LogError("database could not enable WAL journal mode")
        db.execute("PRAGMA synchronous = FULL")
        db.execute("PRAGMA foreign_keys = ON")
        db.executescript(_SCHEMA)
        with db:
            db.execute(
                """INSERT INTO evolve_jobs (
                    id, created_at, repository, base_revision, program, unit,
                    evaluator_digest, spec_json, budget_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (job_id, created_at, spec.repository, spec.base_revision, spec.program,
                 spec.evaluator.unit, evaluator_digest, json.dumps(spec.as_dict()),
                 json.dumps(spec.budget)),
            )
    except BaseException:
        db.close()
        raise
    return Job(db, job_id, clock=clock)


def read_jobs(path) -> list[dict]:
    """Read jobs newest first, including any left unfinished by an interruption."""
    uri = Path(path).absolute().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT * FROM evolve_jobs ORDER BY created_at DESC, rowid DESC",
        )]
