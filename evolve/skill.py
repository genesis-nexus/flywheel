"""Search a skill on training failures, then compare three paired held-out arms."""
import json
import math
from pathlib import Path
from statistics import mean

from .reflect import search, validate_text
from .rollout import rollout
from .spec import _bounded_int


def smoke_tasks():
    tasks = Path(__file__).resolve().parents[1] / "benchmarks/coding_harness/tasks"
    for name in ("duration", "intervals", "paginate", "slugify"):
        folder = tasks / name
        yield dict(id=name, toy=True, summary=json.loads((folder / "task.json").read_text())["instruction"],
                   buggy_files={p.name: p.read_text() for p in (folder / "repo").glob("*.py")},
                   test_files={"check.py": (folder / "check/check.py").read_text()}, command=["python3", "check.py"])


def _bank(rows):
    seen, paths = set(), {"train": set(), "heldout": set()}
    if not isinstance(rows, list):
        raise ValueError("Expected a regression task list")
    for task in rows:
        split = task["split"]
        files = set(task["buggy_files"])
        if (split not in paths or task["id"] in seen or not files or files != set(task["fixed_files"])
                or not task["test_files"] or files.intersection(task["test_files"]) or task.get("toy")
                or task["fixed_files"] == task["buggy_files"]):
            raise ValueError("Invalid, overlapping or duplicate task")
        paths[split].update(files | set(task["test_files"]))
        seen.add(task["id"])
    if not all(paths.values()) or not paths["train"].isdisjoint(paths["heldout"]):
        raise ValueError("Require disjoint source and test paths across nonempty splits")
    train, heldout = ([t for t in rows if t["split"] == split] for split in ("train", "heldout"))
    if max(t["timestamp"] for t in train) > min(t["timestamp"] for t in heldout):
        raise ValueError("Held-out tasks must follow training tasks")
    return train, heldout


def _paired(ctx, tasks, arms, repeats):
    pairs = []
    for i, task in enumerate(tasks):
        for j in range(repeats):
            row = dict(task=task["id"], repeat=j+1)
            order = list(arms)
            if (i + j) % 2:
                order.reverse()
            for key in order:
                ctx.checkpoint()
                result = rollout(ctx, task, arms[key])
                row[key] = dict(passed=result["passed"], tokens=result["tokens"])
            pairs.append(row)
    return pairs


def _metrics(rows, key):
    solved = sum(r[key]["passed"] for r in rows)
    tokens = sum(r[key]["tokens"] for r in rows)
    return dict(rate=solved/len(rows), solved=solved, tokens=tokens,
                tokens_per_solved=tokens/solved if solved else None)


MIN_DECIDED = 6  # decided pairs needed before a sign test can reach 0.05
SIGN_LEVEL = .05


def _comparison(rows, summary, control):
    # Aggregate repeats by task before computing the exact paired sign test.
    differences = {}
    for r in rows:
        key = r["task"]
        differences[key] = differences.get(key, 0) + r["evolved"]["passed"] - r[control]["passed"]
    wins = sum(d > 0 for d in differences.values())
    losses = sum(d < 0 for d in differences.values())
    n = wins + losses
    tail = sum(math.comb(n, i) for i in range(min(wins, losses)+1))
    current, base = summary["evolved"], summary[control]
    gain = current["rate"] - base["rate"]
    cost, reference = current["tokens_per_solved"], base["tokens_per_solved"]
    cost_ok = cost is not None and (reference is None or cost <= 1.2 * reference)
    # A sign test on six decided tasks is the fewest that can reach 0.05 at all
    # (2 * 2**-6 = 0.031). Fewer than that cannot clear the level, so it fails closed.
    decided, p = wins + losses, min(1., 2*tail / (2**n))
    significant = decided >= MIN_DECIDED and p <= SIGN_LEVEL
    return dict(gain=gain, wins=wins, losses=losses, decided=decided, paired_sign_p=p,
                significant=significant, cost_ok=cost_ok,
                passed=gain + 1e-12 >= .10 and cost_ok and significant)


def run(config, ctx):
    train, heldout = _bank(json.loads(ctx.resolve(config["bank"]).read_text()))
    human = validate_text(ctx.resolve(config["skill"]).read_text())
    repeats = _bounded_int(config.get("repeats", 2), "repeats", 5)
    if repeats < 2:
        raise ValueError("Use at least two paired repeats")

    def evaluate(text, task):
        out = rollout(ctx, task, text)
        return dict(out, score=int(out["passed"]))

    def summarize(items):
        return dict(valid=True, quality=mean(r["score"] for r in items))

    winner, metrics = search(ctx, config, train, human, evaluate, summarize)
    report = dict(passed=False, metrics=metrics, winner=None)
    if not winner:
        return dict(report, reason="No distinct valid skill revision")
    arms = dict(none="", human=human, evolved=winner)
    smoke = _paired(ctx, smoke_tasks(), arms, 1)
    metrics.update(smoke=smoke, required_gain=.10, max_relative_cost=1.20)
    if any((r["none"]["passed"] or r["human"]["passed"]) and not r["evolved"]["passed"] for r in smoke):
        return dict(report, reason="Regression on a smoke task")
    pairs = _paired(ctx, heldout, arms, repeats)
    summary = {key: _metrics(pairs, key) for key in arms}
    comparisons = {key: _comparison(pairs, summary, key) for key in ("none", "human")}
    metrics.update(heldout_tasks=len(heldout), repeats=repeats, pairs=pairs, arms=summary, comparisons=comparisons)
    if not all(row["passed"] for row in comparisons.values()):
        return dict(report, reason="Need a 10-point gain over both controls within the cost ceiling")
    return dict(report, passed=True, winner=winner)
