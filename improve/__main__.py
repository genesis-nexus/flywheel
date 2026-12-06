"""python -m improve LEDGER {propose,evaluate,approve,decline,promote,retire,active,status}"""
import argparse
import json
import shlex
import subprocess
import sys

from . import distill, evidence, loop
from .ledger import Ledger


def command_runner(argv):
    """Replay runner: argv is run with the task and lessons as JSON on stdin; it prints {"passed": bool, "cost_cents": int, "steps": int (optional)}."""
    def run(task, lessons):
        done = subprocess.run(argv, input=json.dumps({"task": task, "lessons": lessons}), capture_output=True, text=True, timeout=1800)
        if done.returncode:
            return False, 0
        out = json.loads(done.stdout)
        return bool(out["passed"]), int(out["cost_cents"]), out.get("steps")
    return run


def main(argv=None):
    p = argparse.ArgumentParser(prog="improve")
    p.add_argument("ledger")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("propose"); s.add_argument("--artifact", required=True, help="JSON file: artifact, run_id, attempt, step, template_id")
    s.add_argument("--kind", choices=("correctness", "efficiency"), default="correctness",
                   help="correctness: from a verifier-failed artifact. efficiency: from a verifier-passed artifact with metrics")
    s.add_argument("--metric", choices=("cost_cents", "steps"), default="cost_cents", help="efficiency metric to score (lower is better)")
    s.add_argument("--distiller", required=True, help="command that reads evidence JSON and prints one lesson")
    s.add_argument("--ban", action="append", default=[], help="task-specific text a lesson may not contain")
    s = sub.add_parser("evaluate"); s.add_argument("id", type=int); s.add_argument("--tasks", required=True)
    s.add_argument("--runner", required=True); s.add_argument("--budget-cents", type=int, required=True)
    s.add_argument("--repeats", type=int, default=1); s.add_argument("--digest")
    s.add_argument("--min-gain", type=float, default=None, help="efficiency lessons: required relative held-out reduction (default 0.05)")
    for name in ("approve", "decline"):
        s = sub.add_parser(name); s.add_argument("id", type=int); s.add_argument("--reviewer", required=True); s.add_argument("--note", default="")
    for name in ("promote", "retire"):
        s = sub.add_parser(name); s.add_argument("id", type=int)
    s = sub.add_parser("active"); s.add_argument("template")
    sub.add_parser("status")
    a = p.parse_args(argv)
    ledger = Ledger(a.ledger)
    try:
        if a.cmd == "propose":
            raw = json.load(open(a.artifact, encoding="utf-8"))
            make = evidence.from_pass_artifact if a.kind == "efficiency" else evidence.from_artifact
            item = make(raw["artifact"], raw["run_id"], raw["attempt"], raw["step"], raw["template_id"])
            if item is None:
                print("Not usable %s evidence (verifier result or metrics missing); nothing proposed" % a.kind); return 1
            c = loop.propose(ledger, [item], distill.CommandDistiller(shlex.split(a.distiller)), a.ban, a.kind,
                             a.metric if a.kind == "efficiency" else "")
            print("candidate", c["id"], c["lesson"])
        elif a.cmd == "evaluate":
            options = {} if a.min_gain is None else {"min_gain": a.min_gain}
            r = loop.evaluate(ledger, a.id, a.tasks, command_runner(shlex.split(a.runner)), a.budget_cents, a.repeats, a.digest, **options)
            print("promote-eligible" if r.promote else "rejected", "; ".join(r.reasons))
        elif a.cmd in ("approve", "decline"):
            loop.decide(ledger, a.id, a.reviewer, a.cmd == "approve", a.note); print(a.cmd + "d", a.id)
        elif a.cmd == "promote":
            loop.promote(ledger, a.id); print("promoted", a.id)
        elif a.cmd == "retire":
            loop.retire(ledger, a.id); print("retired", a.id)
        elif a.cmd == "active":
            print(json.dumps(loop.active_lessons(ledger, a.template), indent=1))
        else:
            for r in ledger.all("SELECT id,template_id,state,kind,lesson FROM candidates ORDER BY id"):
                print(r["id"], r["state"], r["kind"], r["template_id"], r["lesson"])
    except (loop.Refused, ValueError, KeyError) as error:
        print("Refused:", error, file=sys.stderr); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
