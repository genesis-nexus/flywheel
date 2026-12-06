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


def decide_efficiency(tasks, base_rates, cand_rates, base_metric, cand_metric, min_gain=0.05, tolerance=0.0):
    """Gate for an efficiency lesson (lower metric is better). Correctness always comes first.

    base_metric / cand_metric map task id -> mean metric over passing runs (a task with no passing run is absent).
    Rejected when any task's pass rate fell (train or held-out, beyond `tolerance`), when held-out tasks
    gained less than `min_gain` (relative cost reduction), or when a held-out task got more expensive.
    A train-only efficiency gain is rejected. Efficiency never trades against pass rate.
    """
    reasons = []
    if set(base_rates) != set(tasks) or set(cand_rates) != set(tasks):
        return GateResult(False, ("incomplete replay: some tasks were not scored",), (), base_rates, cand_rates)
    if not any(split == "heldout" for split in tasks.values()):
        reasons.append("no held-out tasks")
    regressions = tuple(sorted(t for t in tasks if cand_rates[t] < base_rates[t] - tolerance))
    if regressions:
        reasons.append("pass rate regressed on: " + ", ".join(regressions))
    held = [t for t in tasks if tasks[t] == "heldout" and t in base_metric and t in cand_metric and base_metric[t] > 0]
    if not held:
        reasons.append("no held-out task measured on both sides")
    else:
        base_total = sum(base_metric[t] for t in held)
        cand_total = sum(cand_metric[t] for t in held)
        gain = (base_total - cand_total) / base_total
        if not gain >= min_gain or not gain > 0:
            reasons.append("held-out efficiency did not improve by %.0f%% (%.2f -> %.2f)" % (min_gain * 100, base_total, cand_total))
        worse = sorted(t for t in held if cand_metric[t] > base_metric[t])
        if worse:
            reasons.append("held-out task got more expensive: " + ", ".join(worse))
    return GateResult(not reasons, tuple(reasons), regressions, base_rates, cand_rates)
