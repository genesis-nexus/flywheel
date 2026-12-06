"""Replay the frozen set with and without a candidate lesson, under a cost cap."""


class BudgetExceeded(Exception):
    pass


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
            passed, cost = runner(task, lessons)
            spent[0] += int(cost)
            if spent[0] > cap_cents:
                raise BudgetExceeded("replay exceeded %d cents" % cap_cents)
            wins += bool(passed)
        result[task["id"]] = wins / repeats
    return result
