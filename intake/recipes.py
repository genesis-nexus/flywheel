"""Portable references to reviewed workflows. Instructions and bindings stay local."""
import hashlib
import json

from .store import db

FORMAT = "flywheel.recipe.v1"
TRIGGERS = {"upload", "issues", "projects", "dependabot", "scanning", "jira", "qmetry",
            "issue_to_pr", "pr_review"}


def fingerprint(value):
    data = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


def definition(c, template):
    row = c.execute("SELECT definition FROM templates WHERE id=?", (template,)).fetchone()
    if not row:
        raise ValueError("Install the matching workflow template before importing this recipe")
    workflow = json.loads(row[0])
    workflow.setdefault("memory", False)
    for step in workflow["steps"]:
        if step["kind"] == "agent":
            if not step.get("skills"):
                step.pop("skills", None)
            if step.get("prompt") is None:
                step.pop("prompt", None)
    return workflow


def manifest(c, template, trigger):
    if trigger not in TRIGGERS:
        raise ValueError("Unsupported recipe trigger")
    workflow = definition(c, template)
    agents = [s for s in workflow["steps"] if s["kind"] == "agent"]
    adapters = sorted({s["adapter"] for s in agents})
    if "pilot-native" in adapters:
        raise ValueError("Repository build profiles require their own deployment configuration")
    if ("hermes-pr-review" in adapters and trigger != "pr_review"
            or trigger == "pr_review" and template != "hermes-pr-review"
            or trigger == "issue_to_pr" and template != "hermes-coding"):
        raise ValueError("Use the matching repository-bound intake trigger")
    if not any(s["kind"] == "approval" for s in workflow["steps"]):
        raise ValueError("A recipe requires a human approval step")
    refs = {(kind, rev) for step in agents for kind, revisions in
            (("skill", step.get("skills", [])), ("prompt", [step["prompt"]] if step.get("prompt") else []))
            for rev in revisions}
    resources = []
    for kind, rev in sorted(refs):
        row = c.execute("SELECT name,body FROM resources WHERE revision=? AND kind=?", (rev, kind)).fetchone()
        if not row:
            raise ValueError("A pinned prompt or skill revision is unavailable")
        resources.append(dict(kind=kind, revision=rev, sha256=fingerprint(list(row))))
    checks = [dict(step=i, kind=s["kind"], sha256=fingerprint(s)) for i, s in enumerate(workflow["steps"])
              if s["kind"] == "evaluate"]
    return dict(format=FORMAT, template=template, workflow_sha256=fingerprint(workflow),
                trigger=trigger, adapters=adapters, resources=resources, checks=checks,
                reviewer_role="reviewer", max_budget_cents=workflow["budget_cents"])


def verify(c, recipe):
    if not isinstance(recipe, dict) or recipe.get("format") != FORMAT or not isinstance(recipe.get("template"), str):
        raise ValueError("Choose a Flywheel v1 recipe")
    if recipe != manifest(c, recipe["template"], recipe.get("trigger")):
        raise ValueError("The recipe does not match the locally installed workflow and resources")


def export(path, owner, run_id):
    with db(path, write=False) as c:
        row = c.execute("SELECT snapshot FROM runs WHERE id=? AND owner=?", (run_id, owner)).fetchone()
        if not row:
            raise PermissionError("Run unavailable")
        run = json.loads(row[0])
        approved = any(e["actor"] == run["reviewer"] and e["message"].startswith("Approve —")
                       for e in run["events"])
        if run["status"] != "completed" or not approved:
            raise ValueError("Choose a completed run with a reviewer approval")
        template = run["template_id"]
        installed = definition(c, template)
        effective = dict(run["workflow"])
        effective.setdefault("memory", False)
        budget = effective.get("budget_cents")
        if type(budget) is not int or budget > installed["budget_cents"] or {**effective, "budget_cents":installed["budget_cents"]} != installed:
            raise ValueError("Save the run's effective workflow as its own template before exporting")
        source = c.execute("""SELECT s.spec FROM intake_dispatch d JOIN intake_items i ON i.id=d.item
            JOIN intake_sources s ON s.id=i.source WHERE d.run=? LIMIT 1""", (run_id,)).fetchone()
        spec = json.loads(source[0]) if source else {}
        trigger = {"pr-review":"pr_review", "issue-to-pr":"issue_to_pr"}.get(spec.get("recipe"), spec.get("kind", "upload"))
        return manifest(c, template, trigger)
