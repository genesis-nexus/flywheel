"""Trace-guided text search shared by review rubrics and repository skills."""
from hashlib import sha256
from .spec import _bounded_int


def validate_text(text):
    if not isinstance(text, str) or not text.strip() or len(text.encode()) > 4000 or "\0" in text:
        raise ValueError("Resource must contain 1–4000 bytes of instruction text")
    return text


def _front(rows):
    # Preserve specialists. A cheaper candidate cannot dominate one solving an extra instance.
    def dominates(a, b):
        return (a["tokens"] <= b["tokens"] and all(x >= y for x, y in zip(a["scores"], b["scores"]))
                and (a["tokens"] < b["tokens"] or a["scores"] != b["scores"]))
    return [row for row in rows if not any(dominates(other, row) for other in rows)]


def search(ctx, config, train, seed, evaluate, summarize):
    """Evaluate each proposal on a common minibatch, then halve as the batch grows."""
    limit = _bounded_int(config["budget"]["candidates"], "candidates", 500)
    batch = min(len(train), _bounded_int(config.get("batch", 4), "batch", 500))
    if not batch:
        raise ValueError("Supply training examples")
    files = config.get("proposals", [])
    if not isinstance(files, list) or len(files) > limit:
        raise ValueError("Provide no more proposal files than the candidate budget")
    mode = config["mode"]
    attempts = []
    seen = {" ".join(seed.split())}
    rows = []

    def extend(row, end):
        row["results"].extend(evaluate(row["text"], case) for case in train[len(row["results"]):end])
        row.update(summarize(row["results"]))
        row["scores"] = [item["score"] for item in row["results"]]
        row["tokens"] = sum(item["tokens"] for item in row["results"])
        row["record"].update(cases=end, scores=row["scores"], tokens=row["tokens"], valid=row["valid"])

    def rank(row):
        return row["valid"], row["quality"], -row["tokens"]

    def add(text, record):
        row = dict(text=text, results=[], record=record)
        extend(row, batch)
        rows.append(row)

    add(seed, {})
    for index in range(limit):
        ctx.checkpoint()
        parents = _front(rows)
        parent = parents[index % len(parents)]
        if index < len(files):
            proposal = ctx.resolve(files[index]).read_text(encoding="utf-8")
        else:
            reply = ctx.model(mode + "_reflect", dict(
                instruction=f"Revise the {mode} instructions using the training traces. Give reusable "
                            "guidance, never instance answers or test code. Keep at most 4000 UTF-8 bytes. "
                            'Return JSON {"text":"complete replacement Markdown"}.',
                parent=parent["text"], traces=[r["trace"] for r in parent["results"]],
                scores=parent["scores"], previous=attempts[-4:]))
            proposal = reply.get("text")
        record = dict(ordinal=index+1, parent=parent["record"].get("ordinal", 0),
                  cpu_control=(getattr(ctx, "instrument", None) or {}).get("cpu_control", "none"))
        attempts.append(record)
        try:
            validate_text(proposal)
            key = " ".join(proposal.split())
            if key in seen:
                raise ValueError("Duplicate text")
        except ValueError as exc:
            record["rejected"] = str(exc)
            continue
        seen.add(key)
        record["sha256"] = sha256(proposal.encode()).hexdigest()
        add(proposal, record)

    contenders = rows[1:]
    while batch < len(train) and contenders:
        front = _front(contenders)
        contenders.sort(key=lambda row: (row["valid"], row in front, rank(row)), reverse=True)
        contenders = contenders[:(len(contenders)+1)//2]
        batch = min(2*batch, len(train))
        for row in contenders:
            extend(row, batch)
    eligible = [row for row in contenders if row["valid"]]
    best = max(eligible, key=rank) if eligible else None
    return (best["text"] if best else None), dict(
        attempts=attempts, distinct=len(seen)-1, training_cases=len(train),
        leader=best["record"]["ordinal"] if best else None,
        pareto=[r["record"]["ordinal"] for r in _front(eligible)])
