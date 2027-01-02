"""Tune RRF, evolve a bounded packer, then test one leader on later runs."""

from collections import Counter
from dataclasses import asdict, replace
from hashlib import sha256
from itertools import product
import json
import math
import re
from statistics import mean
from time import perf_counter

from memory.ranking import ITEM_BYTES, MAX_BYTES, MAX_ITEMS, Policy, bounded, pack, scope_of
from .proposer import _library
from .spec import _bounded_int


def _matches(text, targets):
    return any(re.search(r"(?<![\w./-])" + re.escape(t) + r"(?![\w/-]|\.\w)", text, re.I) for t in targets)


def split(snapshot):
    """Keep all observations at a timestamp on the same side of the time cut."""
    scope_of(snapshot)
    run_ids, task_ids, rows = set(), set(), []
    for raw in snapshot["rows"]:
        row = dict(raw)
        rid, at, task = row["id"], row["at"], row.get("task_id")
        if (not isinstance(rid, str) or not rid or rid in run_ids or type(at) is not int
                or type(row.get("finished", at)) is not int or row.get("finished", at) < at):
            raise ValueError("Duplicate or invalid replay run")
        run_ids.add(rid)
        if task is not None:
            if not isinstance(task, str) or not task or task in task_ids:
                raise ValueError("Duplicate or invalid agent task")
            task_ids.add(task)
        if (not isinstance(row["query"], str) or len(row["query"].encode()) > 2001
                or not isinstance(row["targets"], list) or not row["targets"]
                or not all(isinstance(t, str) and t.strip() for t in row["targets"])):
            raise ValueError("Expected a bounded query and nonempty replay labels")
        notes = {}
        for note in row["notes"]:
            key = note["id"]
            if (type(key) is not int or key in notes or not isinstance(note["text"], str)
                    or not note["text"] or len(note["text"]) > 601 or type(note["seen"]) is not int
                    or note["seen"] >= at or note["source_run"] == rid):
                raise ValueError("Expected distinct, prior lessons only")
            notes[key] = note
        for channel, cap in (("lexical", 12), ("semantic", 12), ("warm", 2)):
            ids = row[channel]
            if (not isinstance(ids, list) or len(ids) > cap or not all(type(i) is int and i in notes for i in ids)
                    or len(ids) != len(set(ids))):
                raise ValueError(f"Invalid frozen {channel} channel")
        # Denominator includes useful earlier lessons missed by *both* retrievers.
        row["useful"] = {key for key, note in notes.items() if _matches(note["text"], row["targets"])}
        candidates = set(row["lexical"] + row["semantic"] + row["warm"])
        row["notes"] = [{"id": k, "text": notes[k]["text"]} for k in sorted(candidates)]
        if row["useful"]:
            rows.append(row)
    if len(rows) < 2:
        raise ValueError("Need two or more runs with positive retrieval labels")
    rows.sort(key=lambda r: (r["at"], r["id"]))
    cutoff = rows[len(rows) * 3 // 4]["at"]
    # A long-running earlier task cannot teach us anything that was still unknown at the cut.
    train = [row for row in rows if row.get("finished", row["at"]) < cutoff]
    if not train:
        raise ValueError("Replay needs a strictly earlier training period")
    return train, [row for row in rows if row["at"] >= cutoff]


def _evaluate(policy, rows, latency_ms):
    """Measure only ranking and packing. The scorer and labels stay outside the timed function."""
    recalls, used, contexts = [], [], []
    slowest = 0.0
    for row in rows:
        args = (row["query"], row["lexical"], row["semantic"], row["warm"], row["notes"], policy)
        started = perf_counter()
        hints, _ = pack(*args)
        slowest = max(slowest, (perf_counter() - started) * 1000)
        if slowest > latency_ms or hints != pack(*args)[0]:
            raise ValueError("Ranking exceeded its latency cap or varied on identical input")
        texts = {note["id"]: note["text"] for note in row["notes"]}
        ids = {h["id"] for h in hints}
        size = sum(len(h["text"].encode()) for h in hints)
        if (len(hints) > MAX_ITEMS or len(ids) != len(hints) or size > MAX_BYTES
                or any(h["id"] not in texts or not h["text"] or len(h["text"].encode()) > ITEM_BYTES
                       or not texts[h["id"]].startswith(h["text"]) for h in hints)):
            raise ValueError("Ranker returned invalid or over-budget content")
        # The repair prompt joins notes with a newline. Score exactly the bytes it sees.
        parts, visible, remaining = [], set(), MAX_BYTES
        for hint in hints:
            separator = 1 if parts else 0
            if remaining <= separator:
                break
            remaining -= separator
            text = bounded(hint["text"], remaining)
            parts.append(text)
            remaining -= len(text.encode())
            if _matches(text, row["targets"]):
                visible.add(hint["id"])
        recalls.append(len(visible & row["useful"]) / len(row["useful"]))
        contexts.append("\n".join(parts))
        used.append(MAX_BYTES - remaining)
    return dict(recall=mean(recalls), mean_bytes=mean(used), max_ms=slowest), contexts


def _suggest(observed):
    """Discrete tree-structured Parzen estimator with smoothed categorical densities."""
    if not observed:
        return Policy()
    if len(observed) == 1:
        return Policy(6, 4, 1, 5)
    ordered = sorted(observed, key=observed.get, reverse=True)
    split_at = max(1, len(ordered) // 4)
    good, other = ordered[:split_at], ordered[split_at:]
    fields = ("k", "lexical", "semantic", "warm_after")
    counts = [(Counter(getattr(p, field) for p in good), Counter(getattr(p, field) for p in other))
              for field in fields]

    def acquisition(p):
        # Constant normalization factors cancel when ranking points in the same space.
        return math.prod((1 + yes[getattr(p, name)]) / (1 + no[getattr(p, name)])
                         for name, (yes, no) in zip(fields, counts))

    options = (Policy(*args) for args in product((6, 30, 60, 120), range(1, 5), range(1, 5), (0, 1, 3, 5)))
    return max((p for p in options if p not in observed), key=acquisition)


def _population():
    try:
        lib = _library()
    except ImportError:
        raise RuntimeError("Install evolve/requirements.txt for live policy proposals") from None
    return lib, lib.ProgramDatabase(lib.DatabaseConfig(num_islands=1))


def _propose(ctx, history, population):
    # Archive the closed policy language as JSON. The model can recombine these
    # policies, but the scorer and live service never import or eval proposed code.
    lib, db = population
    for index, item in enumerate(history):
        if "policy" in item and str(index) not in db.programs:
            db.add(lib.Program(id=str(index), code=json.dumps(item["policy"]), language="json",
                               metrics={"combined_score": item["recall"]}, iteration_found=index), iteration=index)
    parent, inspirations = db.sample(num_inspirations=2)
    return ctx.model("retrieval_proposal", {
        "instruction": 'Return JSON {"policy":{"k":60,"lexical":1,"semantic":1,"warm_after":3,"strategy":"paths"}}. '
                       'Optimize training recall, then minimize mean_bytes. Integer ranges k 1..120, lexical and '
                       'semantic weights 1..4, warm_after 0..5. Choose paths (exact filenames), compact '
                       '(score per byte), or diverse (uncovered query terms). Propose a distinct policy.',
        "parent": json.loads(parent.code), "inspirations": [json.loads(p.code) for p in inspirations],
        "recent": [{k: v for k, v in r.items() if k != "max_ms"} for r in history[-8:]],
    })


MIN_DECIDED = 6  # decided tasks needed before a sign test can reach 0.05
SIGN_LEVEL = .05


def _confirm(ctx, bank, heldout, control, candidate, repeats):
    from .rollout import rollout

    tasks = {t["id"]: t for t in bank if t["split"] == "heldout" and not t.get("toy")}
    if len(set(t["id"] for t in bank)) != len(bank) or any(row.get("task_id") not in tasks for row in heldout):
        raise ValueError("Each later replay run needs a unique sealed agent task")
    pairs = []
    for i, row in enumerate(heldout):
        task = tasks[row["task_id"]]
        for repeat in range(repeats):
            arms = [("tuned", control[i]), ("evolved", candidate[i])]
            if (i + repeat) % 2:
                arms.reverse()
            pair = dict(task=task["id"], repeat=repeat + 1)
            for name, prefix in arms:
                ctx.checkpoint()
                result = rollout(ctx, task, prefix)
                if type(result["passed"]) is not bool or type(result["tokens"]) is not int or result["tokens"] <= 0:
                    raise ValueError("Agent confirmation requires measured tokens and verifier results")
                pair[name] = dict(passed=result["passed"], tokens=result["tokens"])
            pairs.append(pair)
    wins = sum(row["evolved"]["passed"] and not row["tuned"]["passed"] for row in pairs)
    losses = sum(row["tuned"]["passed"] and not row["evolved"]["passed"] for row in pairs)
    saved = sum(row["tuned"]["tokens"] - row["evolved"]["tokens"] for row in pairs)
    # Repeats on one task are correlated. Collapse each task before the exact paired sign test.
    deltas = Counter()
    for row in pairs:
        deltas[row["task"]] += row["evolved"]["passed"] - row["tuned"]["passed"]
    up, down = sum(v > 0 for v in deltas.values()), sum(v < 0 for v in deltas.values())
    tail = sum(math.comb(up + down, k) for k in range(min(up, down) + 1))
    # A shorter run that solves nothing is never evidence of better retrieval, and a
    # handful of tasks is not either: six decided tasks is the fewest that can reach 0.05.
    decided, exact_p = up + down, min(1.0, 2 * tail / 2 ** (up + down))
    significant = decided >= MIN_DECIDED and exact_p <= SIGN_LEVEL
    # The token clause is unreachable while MIN_DECIDED and SIGN_LEVEL stand: an even split of
    # decided tasks gives p = 1.0, so a run that only saves tokens is never significant. It stays
    # as recorded debt, deliberately, so the rule still reads as it was decided.
    passed = significant and (wins > losses or (wins == losses and saved > 0 and any(p["evolved"]["passed"] for p in pairs)))
    return dict(passed=passed, wins=wins, losses=losses, tokens_saved=saved, pairs=pairs,
                tuned_pass_rate=mean(row["tuned"]["passed"] for row in pairs),
                evolved_pass_rate=mean(row["evolved"]["passed"] for row in pairs),
                tasks=len(deltas), decided=decided, exact_sign_p=exact_p, significant=significant)


def run(config, ctx):
    raw = ctx.resolve(config["snapshot"]).read_bytes()
    snapshot = json.loads(raw)
    train, heldout = split(snapshot)
    limit = _bounded_int(config["budget"]["candidates"], "candidates", 500)
    latency = _bounded_int(config.get("latency_ms", 25), "latency_ms", 1000)
    repeats = _bounded_int(config.get("repeats", 2), "repeats", 5)
    model = config.get("model_proposals", False)
    if limit < 4 or repeats < 2 or type(model) is not bool:
        raise ValueError("Use >=4 candidates, >=2 repeats and a boolean model_proposals")
    history, observed = [], {}
    tuned_count = min(24, limit // 2)
    for _ in range(tuned_count):
        ctx.checkpoint()
        policy = _suggest(observed)
        score, _ = _evaluate(policy, train, latency)
        observed[policy] = (score["recall"], -score["mean_bytes"])
        history.append(dict(policy=asdict(policy), **score))
    tuned = max(observed, key=observed.get)
    population = _population() if model else None
    leader = None
    for i in range(limit - tuned_count):
        ctx.checkpoint()
        parent = leader or tuned
        # Transport, budget and pause errors propagate. Only malformed replies are rejected.
        answer = _propose(ctx, history, population) if model else None
        try:
            if model:
                if not isinstance(answer, dict) or not isinstance(answer.get("policy"), dict):
                    raise ValueError("Expected a policy")
                proposal = Policy(**answer["policy"])
            elif i < 3:
                proposal = replace(tuned, strategy=("paths", "diverse", "compact")[i])
            else:
                # Mutate a structural leader along one dimension before trying crossovers.
                choices = [replace(parent, **{name: value}) for name, values in (
                    ("warm_after", range(6)), ("lexical", range(1, 5)), ("semantic", range(1, 5)),
                    ("k", (6, 30, 60, 120)), ("strategy", ("paths", "diverse", "compact"))) for value in values]
                proposal = next((p for p in choices if p not in observed), None)
                if proposal is None:
                    proposal = next((replace(p, strategy=s) for p in list(observed)[:tuned_count]
                                     for s in ("paths", "diverse", "compact")
                                     if replace(p, strategy=s) not in observed), None)
                if proposal is None:
                    break
            if proposal in observed or proposal.strategy == "reserve":
                raise ValueError("Expected a novel structural policy")
            score, _ = _evaluate(proposal, train, latency)
        except (TypeError, ValueError) as exc:
            history.append(dict(rejected=str(exc)))
            continue
        history.append(dict(policy=asdict(proposal), **score))
        observed[proposal] = (score["recall"], -score["mean_bytes"])
        if leader is None or observed[proposal] > observed[leader]:
            leader = proposal

    metrics = dict(snapshot_sha256=sha256(raw).hexdigest(), train=len(train), heldout=len(heldout),
                   excluded=len(snapshot["rows"]) - len(train) - len(heldout), cutoff=heldout[0]["at"],
                   candidates=len(history), attempts=history, tuned=asdict(tuned), required_relative_gain=0.10)
    report = dict(passed=False, winner=None, metrics=metrics)
    if leader is None:
        return dict(report, reason="No valid structural candidate")
    # Search is over before any policy sees the later observations.
    baseline, control = _evaluate(tuned, heldout, latency)
    result, candidate = _evaluate(leader, heldout, latency)
    relative = result["recall"] / baseline["recall"] - 1 if baseline["recall"] else None
    metrics.update(leader=asdict(leader), tuned_heldout=baseline, evolved_heldout=result, relative_gain=relative)
    if relative is None or relative + 1e-12 < 0.10:
        return dict(report, reason="Held-out gain below 10% or relative gain undefined")
    if not config.get("bank"):
        return dict(report, reason="Proxy only. Paired agent confirmation requires a task bank")
    bank = json.loads(ctx.resolve(config["bank"]).read_text(encoding="utf-8"))
    agent = _confirm(ctx, bank, heldout, control, candidate, repeats)
    metrics["agent"] = agent
    if not agent["passed"]:
        # Name the real cause: a sample too small to decide is not the same failure as a
        # comparison that ran and lost, and the two need different fixes.
        if not agent.get("significant"):
            return dict(report, reason=(
                f"The sign test was not met: {agent['decided']} decided tasks, p={agent['exact_sign_p']:.3f}. "
                f"At least {MIN_DECIDED} decided tasks and p<={SIGN_LEVEL:g} are required to confirm."))
        return dict(report, reason="No paired improvement in pass rate or tokens")
    policy = dict(version=1, scope=snapshot["scope"], policy=asdict(leader))
    return dict(report, passed=True, winner=json.dumps(policy, indent=2) + "\n")
