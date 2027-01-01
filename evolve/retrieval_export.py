"""Freeze completed Flywheel runs and their as-of PostgreSQL retrieval channels."""

import argparse
import json
import os
from pathlib import Path
import re

from memory.ranking import bounded, terms
from runner.sessions import evidence_id


def _labels(hub, snapshot, step, coding):
    labels = set()
    steps = snapshot["workflow"]["steps"]
    following = next((i for i in range(step + 1, len(steps)) if steps[i]["kind"] == "agent"), len(steps))
    grades = snapshot.get("grades", [])
    for grade in grades:
        if step < grade["step"] < following and any(
            later["step"] == grade["step"] and later["attempt"] > grade["attempt"] and not later["misses"]
            for later in grades
        ):
            labels.update(grade["misses"])
    if not coding or steps[step].get("adapter") != "hermes-coding":
        return labels
    # Never use an unsigned candidate's patch (or a patch-only verification) as a label.
    prior = set()
    for row in hub.execute("""SELECT a.attempt,a.candidate,s.evidence_id FROM coding_attempts a
            LEFT JOIN coding_signoffs s ON s.run=a.run AND s.attempt=a.attempt
            WHERE a.run=? AND a.candidate IS NOT NULL ORDER BY a.attempt""", (snapshot["id"],)):
        candidate = json.loads(row["candidate"])
        if candidate.get("verification") == "patch":
            continue
        if candidate.get("passed") is False and candidate.get("check_name"):
            prior.add(candidate["check_name"])
        if candidate.get("passed") is True and evidence_id(candidate) == row["evidence_id"]:
            labels.update(re.findall(r"^diff --git a/.*? b/(.+)$", candidate["patch"], re.MULTILINE))
            labels.update(prior)
    return labels


def history(hub, owner, workflow, step):
    """Only the original brief and step go into the query. Later outcomes stay in labels."""
    coding = hub.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='coding_attempts'").fetchone()
    runs = {}
    for row in hub.execute("""SELECT id,created,snapshot FROM runs WHERE owner=? AND status='completed'
            AND json_extract(snapshot,'$.template_id')=? AND json_extract(snapshot,'$.workflow.memory')=1
            ORDER BY created,id""", (owner, workflow)):
        snap = json.loads(row["snapshot"])
        steps = snap["workflow"]["steps"]
        if snap["owner"] != owner or snap["id"] != row["id"] or not 0 <= step < len(steps):
            continue
        agent = steps[step]
        if agent["kind"] != "agent" or not snap["events"]:
            continue
        query = bounded(snap["brief"], 1400) + "\n" + bounded(agent["name"] + " " + agent.get("instruction", ""), 600)
        runs[row["id"]] = dict(id=row["id"], at=row["created"], query=query,
                               finished=max(event["at"] for event in snap["events"]),
                               targets=sorted(_labels(hub, snap, step, coding)))
    return runs


def freeze(memory, owner, workflow, step, *, vectors=None, task_ids=None, embed_queries=False):
    """Freeze top lists, so replay never needs embeddings, a database or a model."""
    scope = (memory.workspace, owner, workflow, step)
    with memory.hub() as hub:
        runs = history(hub, owner, workflow, step)
    if embed_queries:
        if vectors is not None:
            raise ValueError("Choose either recorded vectors or query embedding")
        vectors = dict(model_space=memory.embeddings.space, queries={
            rid: json.loads(memory.embeddings.vector(run["query"])) for rid, run in runs.items() if run["targets"]
        })
    rows = []
    with memory.pg() as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        evidence = db.execute("""SELECT l.id,left(l.note,601) AS text,e.run_id,e.occurred
            FROM fw_memory_evidence e JOIN fw_memory_lessons l ON l.id=e.lesson AND e.workspace=l.workspace
            WHERE l.workspace=%s AND l.owner=%s AND l.workflow=%s AND l.step=%s AND NOT l.retired
            ORDER BY e.occurred,e.id""", scope).fetchall()
        for run in runs.values():
            if not run["targets"]:
                continue
            # Count only observations available when this run started. A reviewer may
            # write a correction long before the corresponding run actually completes.
            notes = {}
            for item in evidence:
                source = runs.get(item["run_id"])
                if not source or source["id"] == run["id"] or max(source["finished"], item["occurred"]) >= run["at"]:
                    continue
                key = item["id"]
                notes[key] = dict(id=key, text=item["text"], source_run=source["id"], seen=item["occurred"],
                                  observations=notes.get(key, {}).get("observations", 0) + 1)
            if not notes:
                continue
            warm = sorted(notes, key=lambda k: (-notes[k]["observations"], -notes[k]["seen"], -k))[:2]
            lexical = db.execute("""SELECT id,ts_rank(to_tsvector('simple',note),q) AS score
                FROM fw_memory_lessons,websearch_to_tsquery('simple',%s) q
                WHERE id=ANY(%s) AND to_tsvector('simple',note) @@ q""",
                (" OR ".join(terms(run["query"])), list(notes))).fetchall()
            lexical.sort(key=lambda r: (-r["score"], -notes[r["id"]]["seen"], -r["id"]))
            semantic = []
            if vectors is not None:
                vector = json.dumps(vectors["queries"][run["id"]], allow_nan=False)
                semantic = db.execute("""WITH eligible AS MATERIALIZED
                    (SELECT id,embedding FROM fw_memory_lessons WHERE id=ANY(%s) AND model_space=%s)
                    SELECT id FROM eligible WHERE embedding <=> %s::vector <= 0.45
                    ORDER BY embedding <=> %s::vector,id DESC LIMIT 12""",
                    (list(notes), vectors["model_space"], vector, vector)).fetchall()
            rows.append(dict(run, lexical=[r["id"] for r in lexical[:12]], warm=warm,
                             semantic=[r["id"] for r in semantic], notes=list(notes.values()),
                             task_id=(task_ids or {}).get(run["id"])))
    return dict(version=1, scope=list(scope), model_space=vectors and vectors["model_space"], rows=rows)


def main():
    from memory.store import Memory

    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("hub-db", "owner", "workflow", "output"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--step", type=int, required=True)
    channel = parser.add_mutually_exclusive_group()
    channel.add_argument("--vectors", type=Path, help="JSON with model_space and frozen query vectors by run ID")
    channel.add_argument("--embed-queries", action="store_true",
                         help="Send queries once to the configured embedding service during export")
    parser.add_argument("--task-ids", type=Path, help="JSON mapping run IDs to paired agent task IDs")
    args = parser.parse_args()
    if "FLYWHEEL_ORCHESTRATION_DSN" in os.environ:
        parser.error("Use a SQLite hub snapshot for the replay export")
    encoder = None
    if args.embed_queries:
        from memory.embeddings import Embeddings
        encoder = Embeddings(os.environ["FLYWHEEL_EMBEDDINGS_URL"], os.environ["FLYWHEEL_EMBEDDINGS_MODEL"],
                             int(os.environ["FLYWHEEL_EMBEDDINGS_DIMENSIONS"]), os.getenv("FLYWHEEL_EMBEDDINGS_KEY"))
    memory = Memory(args.hub_db, os.environ["FLYWHEEL_MEMORY_DSN"], os.environ["FLYWHEEL_MEMORY_WORKSPACE"], encoder)
    snapshot = freeze(memory, args.owner, args.workflow, args.step, embed_queries=args.embed_queries,
                      vectors=args.vectors and json.loads(args.vectors.read_text(encoding="utf-8")),
                      task_ids=args.task_ids and json.loads(args.task_ids.read_text(encoding="utf-8")))
    if not snapshot["rows"]:
        parser.error("No completed, labelled runs with prior lessons in this scope")
    with os.fdopen(os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, allow_nan=False)


if __name__ == "__main__":
    main()
