"""Disposable native execution under a local, operation-scoped supervisor grant."""
import argparse
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from broker import DEFS, broker_timeout, decode, dependency, provider_patch, validate
from isolation import Docker, GUEST, canonical, checkout_pack, digest, require

VERSION = "flywheel.build.v1"


class Supervisor:
    def __init__(self, config, grant, docker=None, broker=provider_patch):
        self.config = config
        self.identity = grant["identity"]
        validate(self.identity, DEFS["identity"])
        require(self.identity["principal"] == config["principal"]
                and self.identity["repository"] == config["repository"]
                and self.identity["backend_id"] == "pilot-native", "Destination not authorized")
        self.attempt = grant["attempt"]
        validate(self.attempt, DEFS["positive"])
        self.cap = grant["reserved_cents"]
        require(type(self.cap) is int and self.cap >= 0, "Missing reservation")
        self.op = self.identity["operation_id"]
        self.name = "flywheel-build-" + digest(canonical(self.identity).encode())[7:47]
        self.docker = docker or Docker()
        self.broker = broker
        self.db = sqlite3.connect(config["database"], isolation_level=None, timeout=35)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
          PRAGMA journal_mode=WAL;
          CREATE TABLE IF NOT EXISTS jobs(
            op TEXT PRIMARY KEY, identity TEXT NOT NULL, inputs TEXT NOT NULL,
            profile TEXT NOT NULL, phase TEXT NOT NULL, cents INTEGER, candidate TEXT,
            attempt INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS events(
            op TEXT NOT NULL, seq INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(op,seq));
        """)

    @contextmanager
    def transaction(self):
        self.db.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def row(self):
        row = self.db.execute("SELECT * FROM jobs WHERE op=?", (self.op,)).fetchone()
        if row and row["identity"] != canonical(self.identity):
            raise PermissionError("Build identity conflict")
        return row

    def frame(self, kind, **fields):
        return dict(protocol=VERSION, kind=kind, identity=self.identity, **fields)

    def watermark(self):
        return self.db.execute("SELECT coalesce(max(seq),0) FROM events WHERE op=?", (self.op,)).fetchone()[0]

    def append(self, kind, **fields):
        seq = self.watermark() + 1
        event = self.frame(kind, seq=seq, attempt=self.row()["attempt"], **fields)
        self.db.execute("INSERT INTO events VALUES(?,?,?)", (self.op, seq, canonical(event)))
        return event

    def response(self, code, seq=0):
        return [self.frame("response", code=code, last_seq=seq)]

    def exchange(self, msg):
        require(msg.get("identity") == self.identity, "Unauthorized build identity")
        kind = msg.get("kind")
        if msg.get("protocol") != VERSION or kind not in ("submit", "lookup", "cancel"):
            return self.response("unsupported")
        validate(msg, DEFS[kind])
        if kind == "cancel":
            return self.cancel()
        with self.transaction():
            row = self.row()
            if kind == "lookup":
                if not row:
                    return self.response("unknown")
                last = self.watermark()
                if msg["after_seq"] > last:
                    return self.response("gap", last)
                rows = self.db.execute("SELECT payload FROM events WHERE op=? AND seq>? ORDER BY seq",
                                       (self.op, msg["after_seq"]))
                return [self.frame("lookup_result", attempt=row["attempt"], last_seq=last)] + [json.loads(r[0]) for r in rows]
            inputs = msg["inputs"]
            if digest(canonical(inputs).encode()) != self.identity["input_digest"]:
                return self.response("conflict")
            if row:
                require(row["inputs"] == canonical(inputs), "Conflicting frozen inputs")
            else:
                self.check_profile(inputs)
                self.docker.check(self.config)
                self.db.execute("INSERT INTO jobs VALUES(?,?,?,?, 'queued',0,NULL,?)",
                                (self.op, canonical(self.identity), canonical(inputs), self.profile_digest(), self.attempt))
            return [self.frame("accepted", attempt=self.row()["attempt"], last_seq=self.watermark())]

    def profile_digest(self):
        return digest(canonical([self.config, digest(GUEST.read_bytes())]).encode())

    def check_profile(self, inputs):
        cfg = self.config
        require(cfg.get("enabled") is True and all(inputs[k] == self.identity[k]
                for k in ("principal", "repository", "backend_id")), "Build profile denied")
        require(inputs["base_ref"] == cfg["base_ref"] and cfg["base_ref"].startswith("refs/heads/")
                and inputs["runtime_digest"] == cfg["image"] and re.fullmatch("sha256:[a-f0-9]{64}", cfg["image"]),
                "Unapproved base ref or image")
        require(inputs["evidence_audience"]["owner"] == self.identity["principal"]
                and inputs["contract_digest"] == digest(canonical(inputs["criteria"]).encode()), "Contract mismatch")
        require(isinstance(cfg["argv"], list) and cfg["argv"] and all(isinstance(a, str) and a for a in cfg["argv"])
                and type(cfg["timeout_seconds"]) is int and 1 <= cfg["timeout_seconds"] <= 600, "Invalid job profile")
        provider = cfg.get("provider")
        cost = provider["max_cents"] if provider else 0
        require(type(cost) is int and 0 <= cost <= inputs["budget_cents"] <= self.cap, "Insufficient reservation")
        if provider:
            broker_timeout(provider)
            require(os.path.isabs(provider["socket"]), "Expected private broker socket")

    def finish(self, status, reason):
        cents = self.row()["cents"]
        if cents is not None:
            self.append("usage", report_id="native-final", total_cents=cents, final=True)
        self.append("outcome", status=status, head_sha=None, reason=reason)
        self.db.execute("UPDATE jobs SET phase=? WHERE op=?", (status, self.op))

    def cancel(self):
        # Persist the fence before Docker I/O. A daemon outage leaves it retryable.
        with self.transaction():
            row = self.row()
            if not row:
                return self.response("unknown")
            prior = self.db.execute("SELECT payload FROM events WHERE op=? AND json_extract(payload,'$.kind')='cancel_ack'",
                                    (self.op,)).fetchone()
            if prior:
                return [json.loads(prior[0])]
            if row["phase"] in ("failed", "no_change"):
                return [self.frame("lookup_result", attempt=row["attempt"], last_seq=self.watermark())]
            if row["phase"] == "handed_off":
                # Downstream authority must check its existing publish intent.
                return [self.append("cancel_ack", disposition="reconcile_delivery")]
            if row["phase"] == "candidate":
                ack = self.append("cancel_ack", disposition="stopping")
                head = json.loads(row["candidate"])["head_sha"]
                self.append("outcome", status="cancelled", head_sha=head, reason="Stopped before candidate handoff")
                self.db.execute("UPDATE jobs SET phase='cancelled',candidate=NULL WHERE op=?", (self.op,))
                return [ack]
            if row["phase"] == "queued":
                ack = self.append("cancel_ack", disposition="stopping")
                self.finish("cancelled", "Execution cancelled before dispatch")
                return [ack]
            self.db.execute("UPDATE jobs SET phase='stopping' WHERE op=?", (self.op,))
        self.docker.remove(self.name)
        with self.transaction():
            if self.row()["phase"] == "stopping":
                ack = self.append("cancel_ack", disposition="stopping")
                self.finish("cancelled", "Native execution stopped")
                return [ack]
        return self.cancel()

    def replace(self):
        # Only the hub can issue a higher attempt grant. Its prior reservation stays bound.
        with self.transaction():
            row = self.row()
            require(row is not None and row["phase"] == "queued" and self.watermark() == 0
                    and self.attempt > row["attempt"], "Unsafe worker replacement")
            require(row["profile"] == self.profile_digest(), "Assigned profile changed")
            self.check_profile(json.loads(row["inputs"]))
            self.db.execute("UPDATE jobs SET attempt=? WHERE op=?", (self.attempt, self.op))

    def work(self, memory=None):
        with self.transaction():
            row = self.row()
            require(row is not None and row["phase"] == "queued", "Operation unavailable for dispatch")
            require(row["attempt"] == self.attempt, "Stale worker grant")
            inputs = json.loads(row["inputs"])
            require(row["profile"] == self.profile_digest(), "Assigned profile changed")
            self.check_profile(inputs)
            self.docker.check(self.config)
            self.db.execute("UPDATE jobs SET phase='running' WHERE op=?", (self.op,))
            self.append("progress", phase="started", head_sha=None)
        try:
            pack = checkout_pack(self.config, inputs)
            deps = dependency(self.config)
            patch = b""
            provider = self.config.get("provider")
            if provider:
                with self.transaction():
                    require(self.row()["phase"] == "running", "Operation stopped")
                    self.db.execute("UPDATE jobs SET cents=NULL WHERE op=?", (self.op,))
                patch, cents = self.broker(provider, self.identity, inputs, pack)
                with self.transaction():
                    self.db.execute("UPDATE jobs SET cents=? WHERE op=?", (cents, self.op))
                    if self.row()["phase"] in ("cancelled","failed"):
                        self.append("usage", report_id="native-final", total_cents=cents, final=True)
                        return
            payload = dict(base=inputs["base_sha"], criteria=inputs["criteria"], argv=self.config["argv"],
                           pack=base64.b64encode(pack).decode(),
                           dependencies=base64.b64encode(deps).decode(), patch=base64.b64encode(patch).decode())
            if memory:
                require(isinstance(memory,list) and len(memory)<=5 and sum(len(h["text"].encode()) for h in memory)<=2400,
                        "Memory exceeds execution limit")
                payload["memory"]=[{"id":h["id"],"text":h["text"]} for h in memory]
            with self.transaction():
                require(self.row()["phase"] == "running", "Operation stopped")
                self.docker.create(self.name, self.config)
                self.append("progress", phase="building", head_sha=None)
            candidate = self.docker.execute(self.name, self.config, payload)
            self.docker.remove(self.name)
            with self.transaction():
                if self.row()["phase"] != "running":
                    return
                if candidate["head_sha"] == inputs["base_sha"]:
                    self.finish("no_change", "Checkout has no changes")
                else:
                    self.db.execute("UPDATE jobs SET phase='candidate',candidate=? WHERE op=?",
                                    (canonical(candidate), self.op))
                    self.append("usage", report_id="native-final", total_cents=self.row()["cents"], final=True)
                    self.append("progress", phase="validating", head_sha=candidate["head_sha"])
        except Exception:
            self.recover()
            raise

    def recover(self):
        with self.transaction():
            row = self.row()
            if row and row["phase"] == "running":
                require(row["attempt"] == self.attempt, "Stale worker grant")
                self.docker.remove(self.name)
                self.finish("failed", "Native execution interrupted; reconcile unknown usage")
                return
        if row and row["phase"] == "stopping":
            self.cancel()

    def candidate(self):
        with self.transaction():
            row = self.row()
            require(row is not None and row["phase"] in ("candidate", "handed_off"), "No candidate available")
            self.db.execute("UPDATE jobs SET phase='handed_off' WHERE op=?", (self.op,))
            return json.loads(row["candidate"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--grant", required=True, type=Path)
    parser.add_argument("action", choices=("exchange", "work", "recover", "replace", "candidate"))
    args = parser.parse_args()
    os.umask(0o077)
    supervisor = Supervisor(decode(args.config.read_bytes()), decode(args.grant.read_bytes()))
    try:
        if args.action == "exchange":
            data = sys.stdin.buffer.read(65537)
            require(len(data) <= 65536, "Frame too large")
            print(canonical(supervisor.exchange(decode(data))))
        elif args.action == "candidate":
            print(canonical(supervisor.candidate()))
        else:
            getattr(supervisor, args.action)()
    finally:
        supervisor.db.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, sqlite3.Error, TimeoutError) as exc:
        sys.exit("Native supervisor: " + str(exc))
