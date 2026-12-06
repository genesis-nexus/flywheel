"""The promotion gate: a pure function over replay scores."""
from dataclasses import dataclass


@dataclass(frozen=True)
class GateResult:
    promote: bool
    reasons: tuple
    regressions: tuple
    baseline: dict
    candidate: dict


def mean(scores, split, tasks):
    values = [scores[t] for t in tasks if tasks[t] == split]
    return sum(values) / len(values) if values else None


def decide(tasks, baseline, candidate, require_heldout_gain=True, min_gain=0.0, tolerance=0.0):
    """tasks maps task id -> split ('train' or 'heldout'); baseline and candidate map task id -> pass fraction.

    Promote only when no task got worse, the held-out mean rose, and nothing went unmeasured.
    A gain on train tasks alone never promotes: the lesson was written from train failures.
    """
    reasons = []
    if set(baseline) != set(tasks) or set(candidate) != set(tasks):
        return GateResult(False, ("incomplete replay: some tasks were not scored",), (), baseline, candidate)
    if not any(split == "heldout" for split in tasks.values()):
        reasons.append("no held-out tasks")
    regressions = tuple(sorted(t for t in tasks if candidate[t] < baseline[t] - tolerance))
    if regressions:
        reasons.append("regressed on: " + ", ".join(regressions))
    held_base, held_cand = mean(baseline, "heldout", tasks), mean(candidate, "heldout", tasks)
    if require_heldout_gain and held_base is not None and not held_cand - held_base > min_gain:
        reasons.append("held-out did not improve (%.2f -> %.2f)" % (held_base, held_cand))
    all_base = sum(baseline.values()) / len(tasks)
    all_cand = sum(candidate.values()) / len(tasks)
    if not all_cand - all_base > min_gain:
        reasons.append("overall did not improve (%.2f -> %.2f)" % (all_base, all_cand))
    return GateResult(not reasons, tuple(reasons), regressions, baseline, candidate)
