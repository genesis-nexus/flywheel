"""Read a consistent board snapshot from the intake ledger and authoritative hub runs."""
import json
from urllib.parse import urlsplit
from .providers import digest
from .store import identity

RUN_STAGE = {
    "queued": ("ready", "Waiting for runner"),
    "running": ("active", "Running"),
    "review": ("review", "Awaiting approval"),
    "completed": ("done", "Completed"),
    "failed": ("blocked", "Build failed"),
    "cancelled": ("blocked", "Cancelled"),
    "rejected": ("blocked", "Rejected"),
    "budget_blocked": ("blocked", "Budget limit"),
}
INTAKE_STAGE = {
    "ineligible": ("backlog", "Waiting on source"),
    "baseline": ("backlog", "Available for backfill"),
    "review": ("review", "Brief needs review"),
    "queued": ("ready", "Queued for launch"),
    "out of scope": ("backlog", "Outside source scope"),
    "skipped": ("backlog", "Skipped"),
    "composed": ("backlog", "Split or merged"),
}
INACTIVE = {"skipped", "composed", "out of scope"}


def make_card(key, spec, record, workflow):
    reference = record["evidence"].get("issue") or record["evidence"].get("filename") or record["key"]
    link = record.get("link") or ""
    if link.startswith("https://github.com/"):
        parts = urlsplit(link).path.strip("/").split("/")
        if len(parts)>=4 and parts[-1].isdigit():
            reference = "/".join(parts[:2]) + "#" + parts[-1]
    return {
        "id": digest(key), "key": record["key"], "title": record["title"],
        "owner": key[0], "family": key[1], "workflow": workflow,
        "repository": spec["repository"], "kind": spec["kind"], "reviewer": spec["reviewer"],
        "reference": reference, "link": link if link.startswith("https://") else None,
        "revision": record["revision"], "archived": False,
    }


def cards(c, user):
    owner = user["id"]
    names = {row[0]: json.loads(row[1]).get("name", row[0])
             for row in c.execute("SELECT id,definition FROM templates")}
    board = {}
    # A pinned build keeps its own card if a later build-input revision arrives.
    # Release only the run summaries this principal could read through the hub.
    launches = c.execute("""
        SELECT d.*,i.source source_id,i.state item_state,s.spec,s.enabled,r.status,
               json_extract(r.snapshot,'$.cursor') cursor,
               json_extract(r.snapshot,'$.attempt') attempt,
               json_array_length(r.snapshot,'$.workflow.steps') steps,
               json_extract(r.snapshot,'$.spent_cents') accounted,
               CASE WHEN json_extract(r.snapshot,'$.artifacts[#-1].attempt')=json_extract(r.snapshot,'$.attempt')
                 THEN CASE WHEN json_extract(r.snapshot,'$.artifacts[#-1].artifact.tests_passed')=1
                            OR json_extract(r.snapshot,'$.artifacts[#-1].artifact.patch_verified')=1
                            THEN 1 ELSE 0 END END verified,
               o.pr_number,
               json_extract(r.snapshot,'$.workflow.steps[' || json_extract(r.snapshot,'$.cursor') || '].name') step
        FROM intake_dispatch d
        JOIN intake_items i ON i.id=d.item JOIN intake_sources s ON s.id=i.source
        LEFT JOIN runs r ON r.id=d.run AND r.owner=d.owner
        LEFT JOIN coding_signoffs a ON a.run=r.id AND json_extract(s.spec,'$.recipe')='issue-to-pr'
        LEFT JOIN outcomes o ON o.run_id=a.run AND o.ordinal=a.ordinal
        WHERE (d.owner=? AND (? OR r.id IS NOT NULL))
           OR (r.reviewer=? AND json_extract(s.spec,'$.recipe') IN ('issue-to-pr','pr-review'))
        ORDER BY d.rowid DESC""", (owner, user["role"] in ("editor","admin"), owner))
    for row in launches:
        spec, record = json.loads(row["spec"]), json.loads(row["snapshot"])
        key = tuple(row[name] for name in ("owner","family","canonical","version"))
        card = make_card(key, spec, record, names.get(row["template"],row["template"]))
        if row["run"]:
            lane, status = RUN_STAGE.get(row["status"], ("blocked","Run unavailable"))
        elif row["error"]:
            lane, status = "blocked", "Launch failed"
        elif not row["enabled"]:
            lane, status = "blocked", "Source paused"
        else:
            lane, status = "ready", "Awaiting launch"
        if (not row["run"] and lane != "blocked" and row["item_state"] in INACTIVE
                or row["run"] and lane == "review"
                and (row["item_state"] == "ineligible" or row["item_state"] in INACTIVE)):
            # Nobody will sign off or launch this; show where the item itself stands.
            # A queued or running run keeps its own label, as it keeps its slot.
            lane, status = INTAKE_STAGE.get(row["item_state"], ("blocked","Check launch history"))
        card.update(lane=lane, label=status, run=row["run"], receipt=row["id"],
                    step=row["step"], cursor=row["cursor"], steps=row["steps"], attempt=row["attempt"],
                    item=row["item"], source=row["source_id"], error=row["error"])
        if spec.get("recipe") == "issue-to-pr" and row["run"]:
            card["issue_result"] = {"accounted": row["accounted"], "verified": row["verified"],
                                    "pr": row["pr_number"]}
            if row["pr_number"]:
                card["label"] = "Draft PR opened"
            elif row["status"] == "completed":
                card["label"] = "Approved for publication"
        if spec.get("recipe") == "pr-review" and row["run"]:
            card["review_result"] = {"accounted": row["accounted"],"revision":record["revision"]}
        board[key] = card

    if user["role"] not in ("editor","admin"):
        return list(board.values())

    held = {tuple(row[:4]):row[4] for row in c.execute(
        "SELECT owner,family,canonical,version,reason FROM intake_holds WHERE owner=?", (owner,))}
    # Prefer an actionable source if multiple feeds observe the same work.
    observed = c.execute("""SELECT i.*,s.spec,s.enabled FROM intake_items i JOIN intake_sources s
      ON s.id=i.source WHERE s.owner=? ORDER BY s.enabled DESC,
      CASE i.state WHEN 'review' THEN 0 WHEN 'queued' THEN 1 WHEN 'baseline' THEN 2
      WHEN 'ineligible' THEN 3 ELSE 4 END,i.seen DESC,i.id""", (owner,))
    for row in observed:
        spec, record = json.loads(row["spec"]), json.loads(row["snapshot"])
        key = identity(owner, spec, record)
        if key in board:
            continue
        state = row["state"]
        lane, label = INTAKE_STAGE.get(state, ("blocked","Check launch history"))
        reason = held.get(key)
        if reason:
            lane, label = "blocked", "On hold"
        elif not row["enabled"] and state not in INACTIVE:
            lane, label = "blocked", "Source paused"
        card = make_card(key,spec,record,names.get(spec["template"],spec["template"]))
        card.update(lane=lane,label=label,item=row["id"],source=row["source"],state=state,
                    hold=reason,enabled=bool(row["enabled"]),archived=state in INACTIVE and not reason)
        board[key] = card
    return list(board.values())
