"""propose -> evaluate -> approve -> promote. Each step checks the one before it in the ledger."""
import json
import time

from . import distill, evalset, gate, replay
from .ledger import sha

MAX_ACTIVE = 5
MAX_ACTIVE_BYTES = 2400


class Refused(Exception):
    pass


def propose(ledger, evidence_list, distiller, banned_terms=(), kind="correctness", metric=""):
    """Distill one candidate lesson from verifier evidence. It is not live until it passes replay and approval.

    kind "correctness" takes verifier-failed evidence and is scored on pass rate. kind "efficiency" takes
    verifier-passed evidence with measurements and is scored on `metric` (cost_cents or steps), with pass rate as a hard floor.
    """
    if kind not in ("correctness", "efficiency"):
        raise Refused("Unknown lesson kind %r" % kind)
    if kind == "efficiency" and metric not in ("cost_cents", "steps"):
        raise Refused("Efficiency lessons need metric cost_cents or steps")
    if not evidence_list:
        raise Refused("No verifier evidence")
    if any(e.get("kind", "correctness") != kind for e in evidence_list):
        raise Refused("Evidence kind does not match a %s lesson" % kind)
    template_ids = {e["template_id"] for e in evidence_list}
    if len(template_ids) != 1:
        raise Refused("Evidence must come from one template")
    for item in evidence_list:
        ledger.add_evidence(item)
    lesson = " ".join(distiller(evidence_list[0] if len(evidence_list) == 1 else evidence_list).split())
    problems = distill.check_lesson(lesson, banned_terms, kind)
    candidate = ledger.add_candidate(template_ids.pop(), lesson, [e["id"] for e in evidence_list], kind, metric)
    if problems:
        ledger.set_state(candidate["id"], "rejected", "candidate")
        raise Refused("Lesson rejected: " + "; ".join(problems))
    return candidate


def evaluate(ledger, cid, tasks_path, runner, budget_cents, repeats=1, frozen_digest=None, **gate_options):
    """Replay the frozen set with the active lessons (baseline) and with the candidate added. Runs under one cost cap."""
    candidate = ledger.candidate(cid)
    if candidate["state"] != "candidate":
        raise Refused("Candidate %s is %s" % (cid, candidate["state"]))
    tasks, found = evalset.load(tasks_path, frozen_digest)
    active = ledger.active(candidate["template_id"])
    proposed = active + [candidate["lesson"]]
    if len(proposed) > MAX_ACTIVE or sum(len(x.encode()) for x in proposed) > MAX_ACTIVE_BYTES:
        raise Refused("Retire a lesson first: limit is %d lessons, %d bytes" % (MAX_ACTIVE, MAX_ACTIVE_BYTES))
    spent = [0]
    efficient = candidate["kind"] == "efficiency"
    try:
        if efficient:
            baseline, base_means = replay.score_detailed(tasks, runner, active, repeats, spent, budget_cents)
            scores, cand_means = replay.score_detailed(tasks, runner, proposed, repeats, spent, budget_cents)
        else:
            baseline = replay.score(tasks, runner, active, repeats, spent, budget_cents)
            scores = replay.score(tasks, runner, proposed, repeats, spent, budget_cents)
    except replay.BudgetExceeded as error:
        ledger.run("INSERT INTO replays (candidate,evalset_digest,baseline,scores,promote,reasons,spent_cents,at) VALUES (?,?,?,?,?,?,?,?)",
                   (cid, found, "{}", "{}", 0, json.dumps([str(error)]), spent[0], int(time.time())))
        ledger.set_state(cid, "blocked", "candidate")
        return gate.GateResult(False, (str(error),), (), {}, {})
    detail = {}
    if efficient:
        metric = candidate["metric"]
        detail = {"metric": metric, "baseline": base_means.get(metric, {}), "candidate": cand_means.get(metric, {})}
        result = gate.decide_efficiency(evalset.splits(tasks), baseline, scores, detail["baseline"], detail["candidate"],
                                        **gate_options)
    else:
        result = gate.decide(evalset.splits(tasks), baseline, scores, **gate_options)
    ledger.run("INSERT INTO replays (candidate,evalset_digest,baseline,scores,promote,reasons,spent_cents,at,detail) VALUES (?,?,?,?,?,?,?,?,?)",
               (cid, found, json.dumps(baseline), json.dumps(scores), int(result.promote), json.dumps(list(result.reasons)),
                spent[0], int(time.time()), json.dumps(detail)))
    ledger.set_state(cid, "proposed" if result.promote else "rejected", "candidate")
    return result


def decide(ledger, cid, reviewer, approve, note=""):
    """The human approval. Only a candidate whose gate passed is reviewable, and the approval binds to that replay and lesson text."""
    if not reviewer.strip():
        raise Refused("A named reviewer is required")
    candidate = ledger.candidate(cid)
    if candidate["state"] != "proposed":
        raise Refused("Candidate %s is %s, not awaiting approval" % (cid, candidate["state"]))
    replays = ledger.all("SELECT * FROM replays WHERE candidate=? AND promote=1 ORDER BY id DESC LIMIT 1", (cid,))
    if not replays:
        raise Refused("No passing replay on record")
    ledger.run("INSERT INTO approvals (candidate,replay,lesson_sha,reviewer,decision,note,at) VALUES (?,?,?,?,?,?,?)",
               (cid, replays[0]["id"], candidate["lesson_sha"], reviewer, "approve" if approve else "decline", note, int(time.time())))
    ledger.set_state(cid, "approved" if approve else "declined", "proposed")


def promote(ledger, cid):
    """Make an approved lesson live. Re-checks that the approval still matches the lesson text and a passing replay."""
    candidate = ledger.candidate(cid)
    if candidate["state"] != "approved":
        raise Refused("Candidate %s is %s, not approved" % (cid, candidate["state"]))
    current = sha(candidate["lesson"])  # recompute: the stored hash alone could be stale if the text was edited
    rows = ledger.all("SELECT a.* FROM approvals a JOIN replays r ON r.id=a.replay WHERE a.candidate=? AND a.decision='approve' "
                      "AND r.promote=1 AND a.lesson_sha=? ORDER BY a.id DESC LIMIT 1", (cid, current))
    if not rows:
        raise Refused("Approval does not match this lesson and a passing replay")
    ledger.set_state(cid, "promoted", "approved")


def retire(ledger, cid):
    ledger.set_state(cid, "retired", "promoted")


def active_lessons(ledger, template_id):
    """What a worker may be given: plain advisory text. Nothing here can change permissions, budgets or approvals."""
    return [{"text": text, "advisory": True} for text in ledger.active(template_id)]
