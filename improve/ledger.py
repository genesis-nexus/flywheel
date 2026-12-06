"""SQLite ledger. Every state change is a row, so a promotion can be traced to evidence, replay and approver."""
import hashlib
import json
import sqlite3
import time
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS evidence (id TEXT PRIMARY KEY, template_id TEXT NOT NULL, body TEXT NOT NULL, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS candidates (
  id INTEGER PRIMARY KEY, template_id TEXT NOT NULL, lesson TEXT NOT NULL, lesson_sha TEXT NOT NULL,
  state TEXT NOT NULL CHECK (state IN ('candidate','rejected','blocked','proposed','approved','promoted','declined','retired')),
  evidence_ids TEXT NOT NULL, created INTEGER NOT NULL, kind TEXT NOT NULL DEFAULT 'correctness', metric TEXT NOT NULL DEFAULT '',
  UNIQUE (template_id, lesson_sha));
CREATE TABLE IF NOT EXISTS replays (
  id INTEGER PRIMARY KEY, candidate INTEGER NOT NULL REFERENCES candidates(id), evalset_digest TEXT NOT NULL,
  baseline TEXT NOT NULL, scores TEXT NOT NULL, promote INTEGER NOT NULL, reasons TEXT NOT NULL,
  spent_cents INTEGER NOT NULL, at INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY, candidate INTEGER NOT NULL REFERENCES candidates(id), replay INTEGER NOT NULL REFERENCES replays(id),
  lesson_sha TEXT NOT NULL, reviewer TEXT NOT NULL, decision TEXT NOT NULL CHECK (decision IN ('approve','decline')),
  note TEXT NOT NULL, at INTEGER NOT NULL);
"""


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


class Ledger:
    def __init__(self, path):
        self.path = path
        with self.connect() as db:
            db.executescript(SCHEMA)
            # Ledgers created before efficiency lessons existed get the new columns.
            for table, column, ddl in (("candidates", "kind", "TEXT NOT NULL DEFAULT 'correctness'"),
                                       ("candidates", "metric", "TEXT NOT NULL DEFAULT ''"),
                                       ("replays", "detail", "TEXT NOT NULL DEFAULT '{}'")):
                if column not in [r[1] for r in db.execute("PRAGMA table_info(%s)" % table)]:
                    db.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, column, ddl))

    def connect(self):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def run(self, sql, args=()):
        with closing(self.connect()) as db:
            cursor = db.execute(sql, args)
            db.commit()
            return cursor.lastrowid

    def all(self, sql, args=()):
        with closing(self.connect()) as db:
            return [dict(r) for r in db.execute(sql, args).fetchall()]

    def add_evidence(self, evidence):
        self.run("INSERT OR IGNORE INTO evidence VALUES (?,?,?,?)",
                 (evidence["id"], evidence["template_id"], json.dumps(evidence), int(time.time())))

    def add_candidate(self, template_id, lesson, evidence_ids, kind="correctness", metric=""):
        self.run("INSERT OR IGNORE INTO candidates (template_id,lesson,lesson_sha,state,evidence_ids,created,kind,metric) "
                 "VALUES (?,?,?,?,?,?,?,?)", (template_id, lesson, sha(lesson), "candidate", json.dumps(evidence_ids),
                                              int(time.time()), kind, metric))
        return self.all("SELECT * FROM candidates WHERE template_id=? AND lesson_sha=?", (template_id, sha(lesson)))[0]

    def candidate(self, cid):
        rows = self.all("SELECT * FROM candidates WHERE id=?", (cid,))
        if not rows:
            raise KeyError("No candidate %s" % cid)
        return rows[0]

    def set_state(self, cid, state, expected):
        with closing(self.connect()) as db:
            changed = db.execute("UPDATE candidates SET state=? WHERE id=? AND state=?", (state, cid, expected)).rowcount
            db.commit()
        if not changed:
            raise ValueError("Candidate %s is not in state %s" % (cid, expected))

    def active(self, template_id):
        return [r["lesson"] for r in self.all(
            "SELECT lesson FROM candidates WHERE template_id=? AND state='promoted' ORDER BY id", (template_id,))]
