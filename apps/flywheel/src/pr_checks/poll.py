"""One operator-authorized polling pass against confirmed draft PRs in a named repository."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[4]
sys.path[:0] = [str(ROOT),str(ROOT/"crates/adapters/src/build_delivery"),str(ROOT/"runtime/build-validation")]
from intake.store import db
from github import GitHub
from validator import Validator
from isolation import run

FAILED = {"failure","timed_out","action_required","cancelled","startup_failure"}


def begin(database, owner, repository):
    with db(database) as c:
        jobs = []
        for row in c.execute("""SELECT operation,submission,state FROM build_assignments
                WHERE owner=? AND json_extract(state,'$.intent.repository')=?
                AND json_extract(state,'$.receipts.draft_pr.status')='confirmed'""",(owner,repository)):
            state=json.loads(row["state"])
            pr=state["receipts"]["draft_pr"]["draft_pr_number"]
            c.execute("INSERT OR IGNORE INTO pr_tracking(operation,owner,repository,pr) VALUES (?,?,?,?)",
                      (row["operation"],owner,repository,pr))
            record=c.execute("""UPDATE pr_tracking SET issued=issued+1
                              WHERE operation=? AND owner=? AND repository=? AND pr=? RETURNING issued""",
                             (row["operation"],owner,repository,pr)).fetchone()
            if record:
                jobs.append(dict(op=row["operation"],seq=record[0],intent=state["intent"],pr=pr,submit=json.loads(row["submission"])))
        return jobs


def observe(provider,job):
    intent=job["intent"]
    def read():
        pr=provider.api("/pulls/"+str(job["pr"]))
        valid=(pr["number"]==job["pr"] and pr["state"]=="open" and pr["draft"] and pr["user"]["login"]==provider.bot
               and provider.marker(job["op"]) in (pr.get("body") or "").splitlines()
               and all((pr[k].get("repo") or {}).get("id")==provider.repo_id for k in ("base","head"))
               and all("refs/heads/"+pr[k]["ref"]==intent[k+"_ref"] for k in ("base","head"))
               and pr["base"]["sha"]==intent["base_sha"])
        return pr["head"]["sha"] if valid and re.fullmatch("[a-f0-9]{40}",pr["head"]["sha"]) else None
    head=read()
    if not head:
        return None,[]
    checks=[]
    for page in range(1,11):
        data=provider.api(f"/commits/{head}/check-runs?filter=latest&per_page=100&page={page}")
        for item in data["check_runs"]:
            if item["head_sha"]==head:
                checks.append(dict(id=item["id"],name=item["name"][:120],status=item["status"],conclusion=item["conclusion"]))
        if len(data["check_runs"])<100:
            break
    else:
        raise ValueError("Check count exceeds the pilot limit")
    if read()!=head:
        raise ValueError("Head changed while reading checks")
    return head,sorted(checks,key=lambda check:check["id"])


def apply(database,job,head,checks,policy):
    op=job["op"]
    with db(database) as c:
        current=c.execute("SELECT applied,head,action FROM pr_tracking WHERE operation=?",(op,)).fetchone()
        if not current or current["applied"]>=job["seq"]:
            return
        changed=head!=job["intent"]["head_sha"]
        action=None
        if changed:
            observed=head or "unavailable"
            c.execute("UPDATE build_decisions SET decision='stale',observed=? WHERE operation=?",(observed,op))
            c.execute("""UPDATE runs SET status='rejected',snapshot=json_set(snapshot,'$.status','rejected')
                         WHERE id=(SELECT run_id FROM build_assignments WHERE operation=?)""",(op,))
        if not head:
            action="Reconcile the draft identity, base and branch."
        elif changed or any(check["conclusion"] in FAILED for check in checks):
            rounds,reserved=c.execute("SELECT count(*),coalesce(sum(ceiling),0) FROM pr_followups WHERE operation=?",(op,)).fetchone()
            exists=c.execute("SELECT state FROM pr_followups WHERE operation=? AND head=?",(op,head)).fetchone()
            active=c.execute("SELECT 1 FROM pr_followups WHERE operation=? AND state='running'",(op,)).fetchone()
            if exists:
                action={"queued":"Revalidate this revision.","running":"Reconcile the active validation before retrying.",
                        "verified":"Review the new validation and remaining PR checks.",
                        "blocked":"Inspect the validation evidence before proceeding."}[exists[0]]
            elif rounds>=policy["rounds"] or reserved+policy["round_cents"]>policy["budget_cents"]:
                action="Follow-up limit reached. Hand off to the repository operator."
            elif active:
                action="Reconcile the active validation before retrying."
            else:
                c.execute("INSERT INTO pr_followups VALUES (?,?,?,?, 'queued',NULL,NULL)",(op,head,rounds+1,policy["round_cents"]))
                action="Revalidate this revision."
        c.execute("UPDATE pr_tracking SET applied=?,head=?,checks=?,action=? WHERE operation=?",
                  (job["seq"],head,json.dumps(checks),action,op))


def execute(database,job,head,validate):
    if not head:
        return
    op=job["op"]
    with db(database) as c:
        claimed=c.execute("""UPDATE pr_followups SET state='running',started=? WHERE operation=? AND head=? AND state='queued'
            AND EXISTS (SELECT 1 FROM pr_tracking WHERE operation=? AND head=? AND applied=?)
            AND NOT EXISTS (SELECT 1 FROM pr_followups WHERE operation=? AND state='running')""",
            (int(time.time()),op,head,op,head,job["seq"],op)).rowcount
    if not claimed:
        return
    try:
        proofs=validate(job,head)
        ok=bool(proofs) and all(p["head_sha"]==head and p["verdict"]=="verified" for p in proofs)
    except Exception:
        proofs,ok=[],False
    with db(database) as c:
        c.execute("UPDATE pr_followups SET state=?,proof=? WHERE operation=? AND head=?",
                  ("verified" if ok else "blocked",json.dumps(proofs),op,head))
        c.execute("UPDATE pr_tracking SET action=? WHERE operation=? AND head=?",
                  ("Review the new validation and remaining PR checks." if ok else "Inspect the validation evidence before proceeding.",op,head))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile",type=Path)
    cfg=json.loads(parser.parse_args().profile.read_text())
    policy=cfg["followups"]
    if not all(type(policy[k]) is int and policy[k]>=0 for k in ("rounds","round_cents","budget_cents")):
        raise ValueError("Invalid follow-up limits")
    provider = GitHub.from_profile(cfg, os.environ.get("FLYWHEEL_CHECKS_TOKEN"),
                                   token_file=os.environ.get("FLYWHEEL_CHECKS_TOKEN_FILE"))
    database=os.environ.get("FLYWHEEL_DB",".flywheel/hub.sqlite")
    def validate(job,head):
        base=job["intent"]["base_sha"]
        pack=run(["git","--git-dir",cfg["mirror"],"pack-objects","--stdout","--revs"],f"{head}\n^{base}\n".encode(),limit=4*1024*1024)
        candidate=dict(head_sha=head,pack=base64.b64encode(pack).decode())
        return [e["proof"] for e in Validator(cfg).validate(job["submit"],candidate,head,1,1)]
    for job in begin(database,cfg["principal"],cfg["repository"]):
        try:
            head,checks=observe(provider,job)
        except (OSError,KeyError,ValueError,RuntimeError):
            with db(database) as c:
                c.execute("""UPDATE pr_tracking SET applied=?,action=? WHERE operation=? AND applied<?""",
                          (job["seq"],"Reconnect the checks observer and verify the current draft.",job["op"],job["seq"]))
            continue
        apply(database,job,head,checks,policy)
        execute(database,job,head,validate)


if __name__=="__main__":
    main()
