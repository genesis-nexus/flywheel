"""The same bounded lesson packer serves live queries and offline replay."""

from dataclasses import dataclass
import json
from pathlib import Path
import re

MAX_ITEMS = 5
MAX_BYTES = 2400
ITEM_BYTES = 600


def bounded(text, size):
    return text.encode()[:size].decode("utf-8", "ignore")


def terms(query):
    return list(dict.fromkeys(re.findall(r"[^\W_]+", query.casefold())))[:48]


@dataclass(frozen=True)
class Policy:
    k: int = 60
    lexical: int = 1
    semantic: int = 1
    warm_after: int = 3
    strategy: str = "reserve"

    def __post_init__(self):
        for key, low, high in (("k", 1, 120), ("lexical", 1, 4), ("semantic", 1, 4), ("warm_after", 0, 5)):
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} must be an integer in [{low}, {high}]")
        if self.strategy not in ("reserve", "paths", "diverse", "compact"):
            raise ValueError("Unknown ranking strategy")


def scope_of(record):
    scope = record.get("scope")
    if (record.get("version") != 1 or not isinstance(scope, list) or len(scope) != 4
            or not all(isinstance(x, str) and x for x in scope[:3]) or type(scope[3]) is not int or scope[3] < 0):
        raise ValueError("Expected v1 data with workspace, owner, workflow and step")
    return tuple(scope)


def load_policy(path):
    """An operator can install one reviewed policy, scoped identically to a memory query."""
    if not path:
        return None, Policy()
    record = json.loads(Path(path).read_text(encoding="utf-8"))
    return scope_of(record), Policy(**record["policy"])


def pack(query, lexical, semantic, warm, rows, policy=Policy()):
    """RRF with reserved slots for warm lessons. Inputs have already passed scope checks."""
    by_id = {row["id"]: row for row in rows}
    scores = {}
    for ids, weight in ((lexical, policy.lexical), (semantic, policy.semantic)):
        for index, key in enumerate(ids, 1):
            if key in by_id:
                scores[key] = scores.get(key, 0.0) + weight / (policy.k + index)
    order = sorted(scores, key=lambda key: (-scores[key], -key))
    n = policy.warm_after
    order = list(dict.fromkeys(order[:n] + [key for key in warm if key in by_id] + order[n:]))
    # Keep the original ordering for exact ties, including the warm-start reservation.
    if policy.strategy == "paths":
        paths = set(re.findall(r"[\w./-]+\.[\w-]+", query))
        order.sort(key=lambda key: -len(paths.intersection(re.findall(r"[\w./-]+\.[\w-]+", by_id[key]["text"]))))
    elif policy.strategy == "compact":
        # Reduce pressure on the tail of the pack without letting tiny notes swamp relevance.
        order = sorted(order, key=lambda key: (
            -scores.get(key, 1 / (policy.k + 1)) / (200 + min(ITEM_BYTES, len(by_id[key]["text"].encode())))
        ))
    elif policy.strategy == "diverse":
        # Greedily cover query terms once, then fall back to the original ranking.
        uncovered = set(terms(query))
        coverage = {key: uncovered.intersection(terms(by_id[key]["text"])) for key in order}
        selected = []
        while order and uncovered and len(selected) < MAX_ITEMS:
            best = max(order, key=lambda key: len(uncovered & coverage[key]))
            if not (uncovered & coverage[best]):
                break
            selected.append(best)
            order.remove(best)
            uncovered -= coverage[best]
        order = selected + order

    remaining, result = MAX_BYTES, []
    clipped = len(order) > MAX_ITEMS
    for key in order[:MAX_ITEMS]:
        item = by_id[key]
        text = bounded(item["text"], min(ITEM_BYTES, remaining))
        clipped |= text != item["text"]
        if text:
            result.append(dict(item, text=text))
            remaining -= len(text.encode())
    return result, clipped
