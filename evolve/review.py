"""Score an editable review rubric against localized defects and clean controls."""
from hashlib import sha256
import json

from runner.pr_review import DEFAULT_RUBRIC, changed_lines, report, review_prompt
from runner.hermes_coding import CodingError
from .reflect import search, validate_text
from .spec import _bounded_int


def _historical(tasks):
    """Count one diff per original commit even if later fixes touch it repeatedly."""
    groups = {}
    for task in tasks:
        if task["split"] != "heldout" or not task.get("review"):
            continue
        case = task["review"]
        origin = case["origin"]
        row = groups.setdefault(origin, dict(id="origin-" + origin, origin=origin,
            split="heldout", kind="historical", files=[], bugs=[], fixes=[], heuristic=True))
        row["fixes"].append(task["id"])
        for file in case["files"]:
            prior = next((f for f in row["files"] if f["filename"] == file["filename"]), None)
            if prior is None:
                row["files"].append(file)
            elif prior != file:
                raise ValueError("Inconsistent diff for the same introducing commit")
        for bug in case["bugs"]:
            if bug not in row["bugs"]:
                row["bugs"].append(bug)
    return list(groups.values())


def _examples(config, ctx):
    rows = []
    if config.get("corpus"):
        rows.extend(json.loads(ctx.resolve(config["corpus"]).read_text()))
    if config.get("mutants"):
        for m in json.loads(ctx.resolve(config["mutants"]).read_text()):
            rows.append(dict(id=m["id"], split=m["split"], kind="seeded",
                             files=[dict(filename=m["path"], patch=m["diff"])],
                             bugs=[dict(file=m["path"], line=m["line"])]))
    if config.get("bank"):
        rows.extend(_historical(json.loads(ctx.resolve(config["bank"]).read_text())))
    ids, digests, origins = set(), set(), set()
    for row in rows:
        files = row["files"]
        key = sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()
        if (row["id"] in ids or key in digests or row["split"] not in ("train", "heldout")
                or row["kind"] not in ("seeded", "clean", "historical") or not files
                or any(set(f) != {"filename", "patch"} for f in files)):
            raise ValueError("Duplicate or invalid review evidence")
        ids.add(row["id"])
        digests.add(key)
        if row.get("origin"):
            if row["origin"] in origins:
                raise ValueError("Duplicate historical introduction")
            origins.add(row["origin"])
        if row["kind"] == "historical" and row["split"] != "heldout":
            raise ValueError("Historical defects are reserved for confirmation")
        if bool(row["bugs"]) == (row["kind"] == "clean"):
            raise ValueError("Only clean controls may have no labels")
        changed = changed_lines(files)
        used = set()
        for bug in row["bugs"]:
            line, end = bug["line"], bug.get("end", bug["line"])
            if type(line) is not int or type(end) is not int or not 0 <= end-line <= 2:
                raise ValueError("Use a precise one-to-three line defect location")
            anchors = {(bug["file"], n) for n in range(line, end+1)}
            if used & anchors or not anchors <= changed:
                raise ValueError("Defect labels must be disjoint changed head lines")
            used.update(anchors)
    train, heldout = ([r for r in rows if r["split"] == split] for split in ("train", "heldout"))
    if ({r["kind"] for r in train} != {"seeded", "clean"}
            or {r["kind"] for r in heldout} != {"historical", "seeded", "clean"}):
        raise ValueError("Need seeded and clean diffs in both splits plus sealed historical defects")
    return sorted(train, key=lambda x: x["kind"] == "clean"), heldout


def match(case, response, cap):
    evidence = dict(repository="offline/review", number=1, base="base", head="head", files=case["files"])
    bugs = case["bugs"]
    try:
        comments = report(evidence, response)["findings"]
    except CodingError:
        comments = None
    invalid = comments is None or len(comments) > cap
    if invalid:
        comments = []
    missed = list(bugs)
    for c in comments:
        if c["side"] != "head":
            continue
        for bug in missed:
            if bug["file"] == c["file"] and bug["line"] <= c["line"] <= bug.get("end", bug["line"]):
                missed.remove(bug)
                break
    hits = len(bugs)-len(missed)
    return dict(hits=hits, comments=len(comments), bugs=len(bugs), invalid=invalid, kind=case["kind"],
                score=hits/len(bugs) if bugs else int(not comments and not invalid),
                trace=dict(missed=missed, findings=comments, invalid=invalid,
                           diff=[f["patch"][:1000] for f in case["files"][:2]]))


def _aggregate(items):
    total = sum(r["bugs"] for r in items)
    comments = sum(r["comments"] for r in items)
    hits = sum(r["hits"] for r in items)
    clean = [r for r in items if r["kind"] == "clean"]
    return dict(recall=hits/total if total else 0, precision=hits/comments if comments else 0,
                invalid=sum(r["invalid"] for r in items), bugs=total, comments=comments, hits=hits,
                clean_fpr=sum(bool(r["comments"] or r["invalid"]) for r in clean)/len(clean) if clean else 0)


def run(config, ctx):
    train, sealed = _examples(config, ctx)
    cap = _bounded_int(config.get("comment_cap", 5), "comment_cap", 12)
    seed = validate_text(ctx.resolve(config["rubric"]).read_text()) if config.get("rubric") else DEFAULT_RUBRIC
    floor = config.get("precision_floor", .70)
    if type(floor) not in (float, int) or not .70 <= floor <= 1:
        raise ValueError("Precision floor must be between 0.70 and 1")

    def evaluate(text, case):
        before = ctx.usage["tokens"]
        answer = ctx.model("review", review_prompt(case["files"], rubric=text))
        return dict(match(case, answer, cap), tokens=ctx.usage["tokens"]-before)

    def summarize(items):
        arm = _aggregate(items)
        return dict(valid=not arm["invalid"] and arm["precision"] >= floor, quality=arm["recall"])

    winner, metrics = search(ctx, config, train, seed, evaluate, summarize)
    metrics["confirmation"] = dict(cases=len(sealed), historical_origins=[
        dict(id=case["id"], heuristic=bool(case.get("heuristic")), fixes=case.get("fixes", []))
        for case in sealed if case["kind"] == "historical"])
    result = dict(metrics=metrics, passed=False, winner=None)
    if not winner:
        return dict(result, reason="No distinct rubric cleared training precision and comment limits")
    arms = {"baseline": [], "evolved": []}
    for index, case in enumerate(sealed):
        order = [("baseline", seed), ("evolved", winner)]
        for name, text in order[::(-1 if index % 2 else 1)]:
            arms[name].append(evaluate(text, case))
    for name, items in arms.items():
        metrics[name] = dict(overall=_aggregate(items), **{
            kind: _aggregate([i for i in items if i["kind"] == kind]) for kind in ("historical", "seeded")})
    a, b = metrics["baseline"], metrics["evolved"]
    gain = b["historical"]["recall"] - a["historical"]["recall"]
    metrics.update(historical_gain=gain, precision_floor=floor, comment_cap=cap, required_gain=.08)
    passed = (not a["overall"]["invalid"] and not b["overall"]["invalid"]
              and b["overall"]["clean_fpr"] <= a["overall"]["clean_fpr"]
              and all(b[k]["precision"] >= max(floor, a[k]["precision"]) for k in ("overall", "historical"))
              and b["seeded"]["recall"] >= a["seeded"]["recall"] and gain + 1e-12 >= .08)
    if not passed:
        return dict(result, reason="Held-out recall, precision, clean controls or comment gate failed")
    return dict(result, passed=True, winner=winner)
