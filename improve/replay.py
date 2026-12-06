"""Replay the frozen set with and without a candidate lesson, under a cost cap."""


class BudgetExceeded(Exception):
    pass


def _run_all(tasks, runner, lessons, repeats, spent, cap_cents):
    """Yield (task, passed, metrics) for every run. runner returns (passed, cost_cents) or (passed, cost_cents, steps)."""
    for task in tasks:
        for _ in range(repeats):
            ceiling = int(task.get("ceiling_cents", 0))
            if spent[0] + ceiling > cap_cents:
                raise BudgetExceeded("replay would exceed %d cents" % cap_cents)
            out = runner(task, lessons)
            cost = int(out[1])
            spent[0] += cost
            if spent[0] > cap_cents:
                raise BudgetExceeded("replay exceeded %d cents" % cap_cents)
            metrics = {"cost_cents": cost}
            if len(out) > 2 and out[2] is not None:
                metrics["steps"] = out[2]
            yield task, bool(out[0]), metrics


def score_detailed(tasks, runner, lessons, repeats, spent, cap_cents):
    """Return (pass fraction per task, mean metric over PASSING runs per task and metric).

    Efficiency is only measured on runs that passed, so a lesson cannot look cheap by failing fast.
    """
    wins, seen, sums = {}, {}, {}
    for task, passed, metrics in _run_all(tasks, runner, lessons, repeats, spent, cap_cents):
        tid = task["id"]
        seen[tid] = seen.get(tid, 0) + 1
        if passed:
            wins[tid] = wins.get(tid, 0) + 1
            for name, value in metrics.items():
                sums.setdefault(name, {}).setdefault(tid, []).append(value)
    rates = {t["id"]: wins.get(t["id"], 0) / seen[t["id"]] for t in tasks}
    means = {name: {tid: sum(v) / len(v) for tid, v in per.items()} for name, per in sums.items()}
    return rates, means


def score(tasks, runner, lessons, repeats, spent, cap_cents):
    """Run each task `repeats` times. runner(task, lessons) -> (passed: bool, cost_cents: int).

    `spent` is a one-item list so baseline and candidate share one budget. Raises BudgetExceeded
    before starting any run whose worst case could cross the cap, never after.
    """
    result = {}
    for task in tasks:
        wins = 0
        for _ in range(repeats):
            ceiling = int(task.get("ceiling_cents", 0))
            if spent[0] + ceiling > cap_cents:
                raise BudgetExceeded("replay would exceed %d cents" % cap_cents)
            out = runner(task, lessons)
            passed, cost = out[0], out[1]
            spent[0] += int(cost)
            if spent[0] > cap_cents:
                raise BudgetExceeded("replay exceeded %d cents" % cap_cents)
            wins += bool(passed)
        result[task["id"]] = wins / repeats
    return result
