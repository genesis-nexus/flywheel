"""A frozen evaluation set: tasks with a train/heldout split and a content digest."""
import hashlib
import json


def digest(tasks):
    return hashlib.sha256(json.dumps(tasks, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def load(path, expected_digest=None):
    with open(path, encoding="utf-8") as handle:
        tasks = json.load(handle)["tasks"]
    ids = [t["id"] for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate task ids")
    for task in tasks:
        if task.get("split") not in ("train", "heldout"):
            raise ValueError("Task %s needs split train or heldout" % task.get("id"))
    found = digest(tasks)
    if expected_digest and found != expected_digest:
        raise ValueError("Evaluation set changed since it was frozen")
    return tasks, found


def splits(tasks):
    return {t["id"]: t["split"] for t in tasks}
