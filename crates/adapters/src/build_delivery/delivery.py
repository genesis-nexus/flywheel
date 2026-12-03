"""Trusted publisher. The authenticated hub supplies the persisted v1 intent and next sequence."""
from contextlib import contextmanager
import json
import re
import sqlite3


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


class Publisher:
    def __init__(self, db, provider, principal, repository, base_ref):
        self.provider = provider
        self.scope = (principal, repository, base_ref)
        self.db = sqlite3.connect(db, isolation_level=None, timeout=30)
        self.db.execute("""CREATE TABLE IF NOT EXISTS deliveries(
            operation TEXT PRIMARY KEY, repository TEXT NOT NULL, head_ref TEXT NOT NULL,
            intent TEXT NOT NULL, cancelled INTEGER NOT NULL DEFAULT 0,
            branch_push INTEGER NOT NULL DEFAULT 0, draft_pr INTEGER NOT NULL DEFAULT 0,
            UNIQUE(repository,head_ref))""")

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def record(self, intent):
        idn, dest = intent["identity"], intent["destination"]
        op = idn["operation_id"]
        require(intent["kind"] == "publish_intent" and intent["protocol"] == "flywheel.build.v1"
                and type(intent["attempt"]) is int and intent["attempt"] > 0, "Expected a v1 publish intent")
        require(idn["repository"] == dest["repository"] and
                (idn["principal"], dest["repository"], dest["base_ref"]) == self.scope, "Destination denied")
        require(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_-]{0,127}", op)
                and dest["head_ref"] == "refs/heads/flywheel/" + op and dest["base_ref"] != dest["head_ref"],
                "Invalid operation branch")
        for sha in [dest["base_sha"], dest["head_sha"]] + ([dest["expected_prior_sha"]] if dest["expected_prior_sha"] is not None else []):
            require(re.fullmatch("[0-9a-f]{40}", sha), "Invalid commit")
        with self.transaction():
            self.db.execute("INSERT INTO deliveries(operation,repository,head_ref,intent) VALUES(?,?,?,?) ON CONFLICT(operation) DO NOTHING",
                            (op, dest["repository"], dest["head_ref"], canonical(intent)))
            self.check(intent)

    def check(self, intent):
        row = self.db.execute("SELECT intent FROM deliveries WHERE operation=?", (intent["identity"]["operation_id"],)).fetchone()
        require(row and row[0] == canonical(intent), "Unknown or conflicting intent")

    def cancel(self, intent):
        with self.transaction():
            self.check(intent)
            self.db.execute("UPDATE deliveries SET cancelled=1 WHERE operation=?", (intent["identity"]["operation_id"],))

    def arm(self, intent, effect):
        require(effect in ("branch_push", "draft_pr"), "Invalid effect")
        # Commit the one-shot permission before provider I/O. A process lost in this
        # window leaves an operator action even when the provider still appears empty.
        with self.transaction():
            self.check(intent)
            return self.db.execute(f"UPDATE deliveries SET {effect}=1 WHERE operation=? AND cancelled=0 AND {effect}=0",
                                   (intent["identity"]["operation_id"],)).rowcount == 1

    def receipt(self, intent, effect, seq, status, action=None, number=None):
        return dict(protocol="flywheel.build.v1", kind="effect_receipt", identity=intent["identity"],
                    attempt=intent["attempt"], seq=seq, effect=effect, destination=intent["destination"],
                    status=status, operator_action=action, draft_pr_number=number)

    def observe(self, intent, effect, seq):
        d = intent["destination"]
        op = intent["identity"]["operation_id"]
        repo = d["repository"]
        receipt = lambda status, action=None, number=None: self.receipt(intent, effect, seq, status, action, number)
        base = self.provider.observe_branch(repo, d["base_ref"])
        head = self.provider.observe_branch(repo, d["head_ref"])
        if base != d["base_sha"] or head not in (d["expected_prior_sha"], d["head_sha"]):
            return receipt("conflict", "Publisher must review the changed base or branch head.")
        if effect == "branch_push":
            return receipt("confirmed") if head == d["head_sha"] else None
        if head != d["head_sha"]:
            return receipt("unresolved", "Publisher must verify the intended branch before opening a draft.")
        result = self.provider.lookup_pr(repo, op, d["base_ref"], base, d["head_ref"], head)
        if result is None:
            return None
        expected = dict(repository=repo, operation=op, base_ref=d["base_ref"], base_sha=base,
                        head_ref=d["head_ref"], head_sha=head, draft=True, status="confirmed")
        if all(result.get(k) == v for k,v in expected.items()) and type(result.get("number")) is int and result["number"] > 0:
            return receipt("confirmed", number=result["number"])
        return receipt("conflict", "Publisher must inspect ambiguous or mismatched draft evidence.")

    def step(self, intent, effect, seq, *, observe_only=False):
        """Return one v1 receipt. Recheck the provider even after a successful response."""
        require(effect in ("branch_push","draft_pr") and type(seq) is int and seq > intent["seq"], "Invalid effect or sequence")
        self.check(intent)
        d = intent["destination"]
        try:
            seen = self.observe(intent, effect, seq)
            if seen:
                return seen
            if not observe_only and self.arm(intent, effect):
                if effect == "branch_push":
                    self.provider.push(d["repository"], d["head_ref"], d["expected_prior_sha"], d["head_sha"])
                else:
                    self.provider.create_draft(d["repository"], intent["identity"]["operation_id"],
                                               d["base_ref"], d["base_sha"], d["head_ref"], d["head_sha"])
                seen = self.observe(intent, effect, seq)
                if seen:
                    return seen
        except (OSError, TimeoutError, RuntimeError):
            pass
        return self.receipt(intent, effect, seq, "unresolved", "Publisher must look up the recorded effect before any further writes.")


def delegated_receipt(intent, event, authenticated_backend, expected_seq):
    """Accept a receipt only from the assigned backend and the current delivery."""
    idn = intent["identity"]
    require(authenticated_backend == idn["backend_id"] and event.get("identity") == idn
            and event.get("protocol") == "flywheel.build.v1" and event.get("kind") == "effect_receipt"
            and event.get("destination") == intent["destination"] and event.get("attempt") == intent["attempt"]
            and event.get("seq") == expected_seq and expected_seq > intent["seq"], "Request reconciliation from assigned backend")
    effect, status = event["effect"], event["status"]
    require(effect in ("branch_push","draft_pr") and status in ("confirmed","conflict","unresolved"), "Unknown receipt")
    number = event.get("draft_pr_number")
    require((type(number) is int and number > 0) if (effect,status)==("draft_pr","confirmed") else number is None,
            "Invalid PR receipt")
    require(event.get("operator_action") is None if status=="confirmed" else bool(event.get("operator_action")), "Missing operator action")
    return event
