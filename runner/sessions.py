"""Coding controls shared by the local launcher, trusted runner and both consoles."""
import hashlib
import json
import time
from intake.store import ISSUE_ORIGINS, db, issue_for_run


class Conflict(ValueError):
    pass


SCHEMA = """
CREATE TABLE IF NOT EXISTS coding_attempts(
 run TEXT NOT NULL, attempt INTEGER NOT NULL, lease TEXT NOT NULL, phase TEXT NOT NULL,
 candidate TEXT, body_hash TEXT, PRIMARY KEY(run,attempt));
CREATE TABLE IF NOT EXISTS coding_events(
 id INTEGER PRIMARY KEY, run TEXT NOT NULL, attempt INTEGER NOT NULL, kind TEXT NOT NULL,
 message TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS coding_events_run ON coding_events(run,attempt,id);
CREATE TABLE IF NOT EXISTS coding_publications(
 run TEXT PRIMARY KEY, attempt INTEGER NOT NULL, digest TEXT NOT NULL, created INTEGER NOT NULL,
 repository TEXT NOT NULL, number INTEGER, head TEXT, url TEXT, UNIQUE(repository,number));
CREATE TABLE IF NOT EXISTS coding_deliveries(
 id TEXT PRIMARY KEY, run TEXT NOT NULL, action TEXT NOT NULL, head TEXT NOT NULL, at INTEGER NOT NULL);
"""


def lease_matches(lease, presented):
    # Older workers pass the UUID. Isolated workers pass its one-way receipt key.
    return bool(lease) and presented in (lease, hashlib.sha256(lease.encode()).hexdigest())


def event(c, rid, attempt, kind, message):
    c.execute("INSERT INTO coding_events(run,attempt,kind,message,at) VALUES(?,?,?,?,?)",
              (rid, attempt, kind, message, int(time.time())))


def evidence_id(candidate):
    return hashlib.sha256(json.dumps(candidate,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def visible(c, rid, user):
    row = c.execute("SELECT snapshot FROM runs WHERE id=?", (rid,)).fetchone()
    run = json.loads(row[0]) if row else {}
    if (run.get("template_id") != "hermes-coding" or
            user["id"] not in (run["owner"], run["reviewer"])):
        raise PermissionError("Run unavailable")
    return run


def initialize(path):
    with db(path) as c:
        c.executescript(ISSUE_ORIGINS + SCHEMA)


class WorkerSession:
    def __init__(self, path, job, publication_base=None):
        self.publication_base = publication_base
        self.path, self.rid, self.attempt, self.lease = path, job["run_id"], job["attempt"], job["lease_id"]
        with db(path) as c:
            self.active(c)
            c.execute("INSERT INTO coding_attempts(run,attempt,lease,phase) VALUES(?,?,?,'checkout')",
                      (self.rid,self.attempt,self.lease))
            event(c,self.rid,self.attempt,"phase","Preparing isolated checkout")

    @classmethod
    def for_job(cls, path, job, publication_base, repository=None):
        with db(path,write=False) as c:
            issue_for_run(c,job["run_id"],repository)
            row = c.execute("SELECT json_extract(snapshot,'$.template_id') FROM runs WHERE id=?",(job["run_id"],)).fetchone()
        if row and row[0] == "hermes-coding":
            return cls(path,job,publication_base)
        return None

    def active(self, c):
        row = c.execute("SELECT snapshot FROM runs WHERE id=?", (self.rid,)).fetchone()
        run = json.loads(row[0]) if row else {}
        lease = run.get("lease") or {}
        if (run.get("status") != "running" or not lease_matches(lease.get("id"), self.lease)
                or run["attempt"] != self.attempt or lease["expires_at"] <= time.time()):
            raise Conflict("Coding run stopped or its lease expired")
        return run

    def check(self):
        with db(self.path, write=False) as c:
            self.active(c)

    def turn(self):
        with db(self.path) as c:
            self.active(c)
            notes = c.execute("SELECT id,message FROM coding_events WHERE run=? AND attempt=? AND kind='followup' ORDER BY id",
                              (self.rid,self.attempt)).fetchall()
            c.execute("UPDATE coding_attempts SET phase='agent' WHERE run=? AND attempt=?", (self.rid,self.attempt))
            event(c,self.rid,self.attempt,"phase","Hermes is editing" if not notes else "Hermes is applying follow-up instructions")
            return [row["message"] for row in notes], notes[-1]["id"] if notes else 0

    def freeze(self, through):
        with db(self.path) as c:
            self.active(c)
            newer = c.execute("SELECT 1 FROM coding_events WHERE run=? AND attempt=? AND kind='followup' AND id>?",
                              (self.rid,self.attempt,through)).fetchone()
            if newer:
                return False
            c.execute("UPDATE coding_attempts SET phase='verify' WHERE run=? AND attempt=?", (self.rid,self.attempt))
            event(c,self.rid,self.attempt,"phase","Collecting the patch and running the independent check")
            return True

    def reviewed_candidate(self):
        """Find the proof attached to the last human request for changes."""
        with db(self.path, write=False) as c:
            run = self.active(c)
            request = run.get("revision_request")
            if not request or request["attempt"] >= self.attempt:
                return None
            prior = request["attempt"]
            row = c.execute("SELECT candidate FROM coding_attempts WHERE run=? AND attempt=?",
                            (self.rid, prior)).fetchone()
            if not row or not row["candidate"]:
                return None
            candidate = json.loads(row["candidate"])
            proof = evidence_id(candidate)
            if any(e["attempt"] == prior and e["artifact"].get("verification_id") == proof
                   for e in run["artifacts"]):
                return prior, candidate
            return None

    def save(self, candidate, body):
        candidate = dict(candidate, base_branch=self.publication_base)
        with db(self.path) as c:
            self.active(c)
            c.execute("UPDATE coding_attempts SET phase='finished',candidate=?,body_hash=? WHERE run=? AND attempt=?",
                      (json.dumps(candidate),hashlib.sha256(body.encode()).hexdigest(),self.rid,self.attempt))
            event(c,self.rid,self.attempt,"phase","Independent check passed" if candidate["passed"] else "Independent check failed")
        return evidence_id(candidate)


def followup(path, rid, user, attempt, text):
    if not isinstance(text,str) or not text.strip() or len(text.encode()) > 2000:
        raise ValueError("Enter a follow-up of 1 to 2,000 bytes")
    with db(path) as c:
        run = visible(c,rid,user)
        if user["id"] != run["owner"]:
            raise PermissionError("Only the owner can steer this run")
        phase = c.execute("SELECT phase FROM coding_attempts WHERE run=? AND attempt=?", (rid,attempt)).fetchone()
        if (run["attempt"] != attempt or run["status"] not in ("queued","running")
                or (phase and phase[0] not in ("checkout","agent"))):
            raise Conflict("This attempt is no longer accepting instructions")
        count = c.execute("SELECT COUNT(*) FROM coding_events WHERE run=? AND attempt=? AND kind='followup'", (rid,attempt)).fetchone()[0]
        if count >= 3:
            raise Conflict("This attempt has reached its three-follow-up limit")
        event(c,rid,attempt,"followup",text.strip())
    return {"queued":True}


def view(path,rid,user,publishing):
    with db(path,write=False) as c:
        run = visible(c,rid,user)
        attempt = run["attempt"]
        stage = c.execute("SELECT phase,candidate FROM coding_attempts WHERE run=? AND attempt=?", (rid,attempt)).fetchone()
        signoff = c.execute("SELECT reviewer FROM coding_signoffs WHERE run=? AND attempt=?", (rid,attempt)).fetchone()
        receipt = c.execute("SELECT number,url,head FROM coding_publications WHERE run=?",(rid,)).fetchone()
        events = [dict(x) for x in c.execute("SELECT attempt,kind,message,at FROM coding_events WHERE run=? ORDER BY id",(rid,))]
        candidate = json.loads(stage["candidate"]) if stage and stage["candidate"] else None
        last = c.execute("SELECT action,head,at FROM coding_deliveries WHERE run=? ORDER BY rowid DESC LIMIT 1",(rid,)).fetchone()
        return dict(attempt=attempt, events=events, phase=stage["phase"] if stage else None, candidate=candidate,
                    receipt=dict(receipt) if receipt and receipt["number"] else None, webhook=dict(last) if last else None,
                    can_publish=bool(publishing and signoff and signoff[0]==user["id"] and candidate and candidate["passed"]
                                     and candidate.get("base_branch") and run["status"]=="completed" and not (receipt and receipt["number"])),
                    can_steer=run["owner"]==user["id"] and run["status"] in ("queued","running")
                              and (not stage or stage["phase"] in ("checkout","agent")),
                    can_stop=run["owner"]==user["id"] and run["status"] in ("queued","running","review"))
