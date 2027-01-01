"""Bind a trusted evolve step to the existing authenticated agent protocol."""
from hashlib import sha256
import json
from pathlib import Path
import time

from intake.store import db
from runner.hermes_coding import ADAPTER_TIMEOUT_BOUNDS, CodingError
from runner.sessions import lease_matches
from runner.subscriptions import configure
from .workflow import run_step
from .workspace import revision

# Leave time for setup, a call already in flight and final artifact collection.
REQUEST_SECONDS = ADAPTER_TIMEOUT_BOUNDS[1]
MAX_MINUTES = (REQUEST_SECONDS - 3600) // 60


class Binding:
    """The submitted job cannot choose a command, repository, model or budget."""

    def __init__(self, spec, repo, ref, image, profile, state, session_db=None):
        self.spec = Path(spec).resolve(strict=True)
        raw = self.spec.read_bytes()
        self.digest = sha256(raw).digest()
        minutes = json.loads(raw).get("budget", {}).get("wall_clock_minutes", 60)
        if type(minutes) is not int or not 1 <= minutes <= MAX_MINUTES:
            raise ValueError(f"Hosted evolution requires a wall clock budget of 1 to {MAX_MINUTES} minutes")
        self.repo, self.image, self.state = repo, image, state
        self.pin = revision(repo, ref)
        self.profile = Path(profile).resolve(strict=True) if profile else None
        self.session_db = session_db
        if self.profile:
            if not session_db:
                raise ValueError("--evolve-profile requires --session-db for owner and lease checks")
            data = self.profile.read_bytes()
            self.profile_digest = sha256(data).digest()
            worker = json.loads(data)
            configure(worker)
            if not worker["subscription"].get("accounts"):
                raise ValueError("Hosted evolution needs a ChatGPT subscription.accounts pool")
            self.owner = worker["subscription"]["owner"]

    def _paused(self, job):
        # Workflows use generated template IDs. Check the active step in the
        # authoritative snapshot, never the adapter or owner from a caller.
        if self.profile:
            if sha256(self.profile.read_bytes()).digest() != self.profile_digest:
                raise CodingError("The bound worker profile changed")
            with db(self.session_db, write=False) as conn:
                row = conn.execute("SELECT snapshot FROM runs WHERE id=?", (job["run_id"],)).fetchone()
            run = json.loads(row[0]) if row else {}
            lease = run.get("lease") or {}
            steps, cursor = run.get("workflow", {}).get("steps", []), run.get("cursor")
            now = time.time()
            if (run.get("owner") != self.owner or run.get("target") != "local/" + self.owner
                    or run.get("status") != "running" or run.get("attempt") != job.get("attempt")
                    or not lease_matches(lease.get("id"), job.get("lease_id"))
                    or lease.get("expires_at", 0) <= now or lease.get("renew_until", float("inf")) <= now
                    or type(cursor) is not int or not 0 <= cursor < len(steps)
                    or steps[cursor].get("kind") != "agent" or steps[cursor].get("adapter") != "evolve"):
                raise CodingError("Evolution requires its owner's active local evolve lease")
        return (self.state / "PAUSE").exists()

    def artifact(self, job):
        if job.get("adapter") != "evolve" or sha256(self.spec.read_bytes()).digest() != self.digest:
            raise ValueError("Unexpected adapter or changed experiment")
        # CodingJobs deduplicates requests. Spending also needs a live hub lease.
        if self._paused(job):
            raise CodingError("Global pause requested")
        output = self.state / "evolve" / job["lease_id"]
        report = run_step(self.spec, repo=self.repo, ref=self.pin, output=output, image=self.image,
                          profile=self.profile, paused=lambda: self._paused(job))
        summary = {k: report[k] for k in ("mode", "base_revision", "passed", "usage", "spec_sha256")}
        summary["evidence"] = output.name
        if report["passed"]:
            winner = output / report["winner"]["file"]
            change = output / "winner.patch"
            body = (change if change.exists() else winner).read_text()
            summary["winner"] = report["winner"]
        else:
            body = report.get("reason", "No confirmed improvement")
        return dict(label=f"Evolution · {report['mode']} · " + ("confirmed" if report["passed"] else "rejected"),
                    body=json.dumps(summary, indent=2) + "\n\n" + body, tests_passed=report["passed"], url=None)
