"""Coding controls shared by the local launcher, trusted runner and both consoles."""
import hashlib
import json
import time
from contextlib import contextmanager
from threading import Event, Thread
from intake.store import ISSUE_ORIGINS, db, issue_for_run


class Conflict(ValueError):
    pass


class LeaseExpired(Conflict):
    def __init__(self, limit):
        super().__init__("Coding run lease expired")
        self.limit = limit


LEASE_SECONDS = 120
HEARTBEAT_SECONDS = 30


def expiry_limit(lease):
    deadline = lease.get("renew_until")
    if deadline is not None and deadline <= lease["expires_at"]:
        seconds = lease.get("agent_seconds")
        return f"agent_seconds={seconds}" if seconds is not None else "renew_until"
    return f"{LEASE_SECONDS}-second lease heartbeat"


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
              (rid, attempt, kind, message, time.time()))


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
        self._heartbeat_error = None
        self.account = None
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

    def active(self, c, now=None):
        if self._heartbeat_error is not None:
            raise self._heartbeat_error
        row = c.execute("SELECT snapshot FROM runs WHERE id=?", (self.rid,)).fetchone()
        run = json.loads(row[0]) if row else {}
        lease = run.get("lease") or {}
        if (run.get("status") != "running" or not lease_matches(lease.get("id"), self.lease)
                or run["attempt"] != self.attempt):
            raise Conflict("Coding run stopped or its claim changed")
        now = time.time() if now is None else now
        deadline = lease.get("renew_until")
        if lease["expires_at"] <= now or (deadline is not None and deadline <= now):
            raise LeaseExpired(expiry_limit(lease))
        return run

    def renew(self, agent_seconds, account=None):
        # The shim has only the receipt key, not the hub's worker token. Update
        # the shared hub store under the same write lock used for stop/finish.
        if type(agent_seconds) is not int or not 60 <= agent_seconds <= 6 * 3600:
            raise ValueError("Invalid agent_seconds for coding lease")
        with db(self.path) as c:
            now = int(time.time())
            run = self.active(c, now)
            lease = run["lease"]
            if lease.get("claimed_at") is not None and lease.get("agent_seconds") is None:
                lease["agent_seconds"] = agent_seconds
                lease["renew_until"] = lease["claimed_at"] + agent_seconds
            deadline = lease.get("renew_until")
            if deadline is None:
                return False  # Older nonrenewable snapshots keep their original expiry.
            lease["expires_at"] = min(now + LEASE_SECONDS, deadline)
            if account is not None:
                lease["account"] = account
            c.execute("UPDATE runs SET snapshot=? WHERE id=?", (json.dumps(run), self.rid))
        if account is not None:
            self.account = account
        if now >= deadline:  # The initial profile pin may shorten the claim to a past deadline.
            raise LeaseExpired(expiry_limit(lease))
        return True

    @contextmanager
    def heartbeat(self, agent_seconds, account):
        self.account = account
        if not self.renew(agent_seconds, account):
            yield
            return
        stop = Event()

        def beat():
            while not stop.wait(HEARTBEAT_SECONDS):
                for attempt in range(2):
                    try:
                        if not self.renew(agent_seconds):
                            return
                        break
                    except Conflict as exc:
                        # A refused renewal is terminal: the claim or the deadline is gone.
                        self._heartbeat_error = exc
                        return
                    except Exception as exc:
                        # A transient store error, such as a locked database, gets one retry before it counts.
                        if attempt:
                            self._heartbeat_error = Conflict(f"Could not renew the coding run lease: {exc}")
                            return

        thread = Thread(target=beat, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()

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

    def save(self, candidate, body):
        candidate = dict(candidate, base_branch=self.publication_base)
        with db(self.path) as c:
            self.active(c)
            c.execute("UPDATE coding_attempts SET phase='finished',candidate=?,body_hash=? WHERE run=? AND attempt=?",
                      (json.dumps(candidate),hashlib.sha256(body.encode()).hexdigest(),self.rid,self.attempt))
            event(c,self.rid,self.attempt,"phase","Independent check passed" if candidate["passed"] else "Independent check failed")
        return evidence_id(candidate)


    def fail(self, reason, record):
        # No lease check: a run that stopped on its lease still records why, for its own attempt only.
        open_phase = next((p["phase"] for p in reversed(record["phases"]) if "ended" not in p), None)
        message = f"Stopped{' during ' + open_phase if open_phase else ''}: {reason}"
        if record["last_output"]:
            message += "\nLast output:\n" + record["last_output"]
        with db(self.path) as c:
            if (candidate := record.get("candidate")) is not None:
                body = candidate["body"]
                c.execute("UPDATE coding_attempts SET phase='finished',candidate=?,body_hash=? "
                          "WHERE run=? AND attempt=? AND lease=?",
                          (json.dumps(dict(candidate, base_branch=self.publication_base)),
                           hashlib.sha256(body.encode()).hexdigest(), self.rid, self.attempt, self.lease))
            event(c,self.rid,self.attempt,"phase",message)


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
        return dict(events=events, phase=stage["phase"] if stage else None, candidate=candidate,
                    receipt=dict(receipt) if receipt and receipt["number"] else None, webhook=dict(last) if last else None,
                    can_publish=bool(publishing and signoff and signoff[0]==user["id"] and candidate and candidate["passed"]
                                     and candidate.get("base_branch") and run["status"]=="completed" and not (receipt and receipt["number"])),
                    can_steer=run["owner"]==user["id"] and run["status"] in ("queued","running")
                              and (not stage or stage["phase"] in ("checkout","agent")),
                    can_stop=run["owner"]==user["id"] and run["status"] in ("queued","running","review"))


def load_tests(loader, suite, pattern):
    """Lease regressions: python -m unittest runner.sessions."""
    import tempfile
    import unittest
    from pathlib import Path
    from unittest.mock import Mock, patch

    class WorkerLeaseTests(unittest.TestCase):
        def setUp(self):
            temp = tempfile.TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            self.path = Path(temp.name) / "hub.sqlite"
            with db(self.path) as c:
                c.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
            initialize(self.path)
            self.run = dict(status="running", attempt=1, lease=dict(
                id="claim", claimed_at=100, expires_at=220, renew_until=1300))
            with db(self.path) as c:
                c.execute("INSERT INTO runs VALUES (?,?)", ("run", json.dumps(self.run)))
            clock = patch(__name__ + ".time", Mock())
            self.clock = clock.start()
            self.addCleanup(clock.stop)
            self.clock.time.return_value = 100
            key = hashlib.sha256(b"claim").hexdigest()
            self.worker = WorkerSession(self.path, dict(run_id="run", attempt=1, lease_id=key))

        def test_hermes_session_summary_extracts_only_the_conclusion_and_read_targets(self):
            import io
            import os
            import sqlite3
            import subprocess
            import sys
            from contextlib import closing
            from .hermes_coding import _SESSION_SUMMARY, _drain_session_summary

            with tempfile.TemporaryDirectory() as home:
                with closing(sqlite3.connect(Path(home) / "state.db")) as state, state:
                    state.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, role, content, tool_calls)")
                    calls = [dict(function=dict(name=name, arguments=json.dumps(args))) for name, args in [
                        ("read_file", dict(path="first.py")),
                        ("search_files", dict(path="src", pattern="second.py")),
                        ("write_file", dict(path="ignored.py")),
                    ]]
                    state.executemany("INSERT INTO messages(role,content,tool_calls) VALUES (?,?,?)", [
                        ("assistant", "I will look", json.dumps(calls)),
                        ("tool", "private tool output", None),
                        ("assistant", "Already implemented.", None),
                        ("assistant", " \n\t", None),
                    ])
                result = subprocess.run([sys.executable, "-I", "-c", _SESSION_SUMMARY],
                                        env=dict(os.environ, HERMES_HOME=home), capture_output=True, check=True)
            summary = {}
            _drain_session_summary(io.BytesIO(result.stdout), subprocess.DEVNULL, summary)
            self.assertEqual(summary, dict(message="Already implemented.",
                                           reads=["read_file: first.py", "search_files: src · second.py"]))

        def test_empty_diff_persists_the_failure_body(self):
            from .hermes_coding import EmptyDiff, _empty_diff_reason

            reason = _empty_diff_reason("Hermes", "Already implemented. token=example " + "é" * 2000,
                                        ["read_file: first.py", "search_files: second.py"], {})
            self.assertLessEqual(len(reason.encode()), 2000)
            self.assertIn("Last assistant message: Already implemented. token=[redacted]", reason)
            self.assertNotIn("example", reason)
            self.assertIn("read_file: first.py; search_files: second.py", reason)
            error = EmptyDiff(reason, "owner/repo", "base")
            self.worker.fail(str(error), dict(phases=[], last_output="", candidate=error.candidate))
            with db(self.path, write=False) as c:
                row = c.execute("SELECT phase,candidate,body_hash FROM coding_attempts").fetchone()
                self.assertEqual(row["phase"], "finished")
                candidate = json.loads(row["candidate"])
                self.assertEqual(candidate["body"], reason)
                self.assertFalse(candidate["passed"])
                self.assertEqual(row["body_hash"], hashlib.sha256(reason.encode()).hexdigest())

        def test_renewal_outlives_legacy_limit_but_not_profile_deadline(self):
            from .hermes_coding import _lease_error

            self.worker.renew(2700, "a1")
            for now in range(130, 2800, 30):
                self.clock.time.return_value = now
                # Account failover or another heartbeat must not reset the deadline.
                self.worker.renew(2700, "a2" if now == 1330 else None)
            self.clock.time.return_value = 2799
            self.worker.check()
            self.clock.time.return_value = 2800
            with self.assertRaises(LeaseExpired) as expiry:
                self.worker.renew(2700)
            self.assertEqual(str(_lease_error(expiry.exception, self.worker.account)),
                             "Coding run lease expired (account: a2, limit: agent_seconds=2700)")

        def test_missed_heartbeat_cannot_revive_a_claim(self):
            self.worker.renew(2700, "a1")
            self.clock.time.return_value = 220
            with self.assertRaises(LeaseExpired) as expiry:
                self.worker.renew(2700)
            self.assertEqual(expiry.exception.limit, "120-second lease heartbeat")

        def test_profile_can_shorten_the_initial_lease(self):
            self.worker.renew(60, "a1")
            self.clock.time.return_value = 160
            with self.assertRaisesRegex(LeaseExpired, "lease expired") as expiry:
                self.worker.renew(2700)
            self.assertEqual(expiry.exception.limit, "agent_seconds=60")

        def test_failure_cleans_up_heartbeat(self):
            from . import hermes_coding

            with patch(__name__ + ".Thread") as thread, patch(__name__ + ".Event") as stop, patch.object(
                hermes_coding, "_coding_artifact", side_effect=hermes_coding.CodingError("agent failed")
            ):
                with self.assertRaisesRegex(hermes_coding.CodingError, "agent failed"):
                    hermes_coding.coding_artifact({"agent_seconds": 2700}, {}, self.worker)
                thread.return_value.start.assert_called_once_with()
                stop.return_value.set.assert_called_once_with()
                thread.return_value.join.assert_called_once_with()

        def test_cancelled_snapshot_refuses_one_beat_without_retry(self):
            with patch(__name__ + ".Thread") as thread, patch(__name__ + ".Event") as stop:
                stop.return_value.wait.side_effect = [False, AssertionError("retried a refused beat")]
                with self.worker.heartbeat(2700, "a1"):
                    self.run.update(status="cancelled", lease=None)
                    with db(self.path) as c:
                        c.execute("UPDATE runs SET snapshot=?", (json.dumps(self.run),))
                    thread.call_args.kwargs["target"]()
                    with self.assertRaisesRegex(Conflict, "claim changed"):
                        self.worker.check()
                stop.return_value.wait.assert_called_once_with(HEARTBEAT_SECONDS)
                with db(self.path, write=False) as c:
                    self.assertEqual(json.loads(c.execute("SELECT snapshot FROM runs").fetchone()[0]), self.run)

    suite.addTests(loader.loadTestsFromTestCase(WorkerLeaseTests))
    return suite
