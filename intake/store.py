"""Durable observations and an atomic receipt in the hub's existing run transaction."""
import os
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from .providers import digest

ISSUE_ORIGINS = """
CREATE TABLE IF NOT EXISTS coding_issue_origins(
 run TEXT PRIMARY KEY, repository TEXT NOT NULL, number INTEGER NOT NULL CHECK(number>0));
"""

SCHEMA = ISSUE_ORIGINS + """
CREATE TABLE IF NOT EXISTS intake_sources(
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, spec TEXT NOT NULL, enabled INTEGER DEFAULT 1,
 initialized INTEGER DEFAULT 0, last_ok INTEGER DEFAULT 0, due INTEGER DEFAULT 0,
 error TEXT DEFAULT '', failures INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS intake_items(
 id TEXT PRIMARY KEY, source TEXT NOT NULL, canonical TEXT NOT NULL, snapshot TEXT NOT NULL,
 state TEXT NOT NULL, seen INTEGER NOT NULL, UNIQUE(source,canonical));
CREATE TABLE IF NOT EXISTS intake_dispatch(
 id TEXT PRIMARY KEY, owner TEXT NOT NULL, family TEXT NOT NULL, canonical TEXT NOT NULL,
 version TEXT NOT NULL, item TEXT NOT NULL, template TEXT NOT NULL, reviewer TEXT NOT NULL,
 target TEXT NOT NULL, brief TEXT NOT NULL, snapshot TEXT NOT NULL, actor TEXT NOT NULL,
 run TEXT, error TEXT DEFAULT '', UNIQUE(owner,family,canonical,version));
CREATE TABLE IF NOT EXISTS intake_holds(
 owner TEXT NOT NULL, family TEXT NOT NULL, canonical TEXT NOT NULL, version TEXT NOT NULL,
 reason TEXT NOT NULL, PRIMARY KEY(owner,family,canonical,version));
CREATE TABLE IF NOT EXISTS intake_files(
 owner TEXT NOT NULL, hash TEXT NOT NULL, name TEXT NOT NULL, bytes BLOB NOT NULL, PRIMARY KEY(owner,hash));
CREATE TABLE IF NOT EXISTS intake_issue_deliveries(
 id TEXT PRIMARY KEY, received INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS intake_issue_wakes(
 source TEXT PRIMARY KEY, delivery TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS intake_match ON intake_dispatch(owner,brief);
CREATE TRIGGER IF NOT EXISTS intake_single_run BEFORE INSERT ON runs
WHEN EXISTS(SELECT 1 FROM intake_dispatch WHERE owner=NEW.owner AND brief=json_extract(NEW.snapshot,'$.brief')
 AND run IS NOT NULL AND run!=NEW.id)
BEGIN SELECT RAISE(ABORT,'Intake run already admitted'); END;
CREATE TRIGGER IF NOT EXISTS require_pr_snapshot BEFORE INSERT ON runs
WHEN json_extract(NEW.snapshot,'$.template_id')='hermes-pr-review'
AND NOT EXISTS(SELECT 1 FROM runs WHERE id=NEW.id)
AND NOT EXISTS(SELECT 1 FROM intake_dispatch d JOIN intake_items i ON i.id=d.item JOIN intake_sources s ON s.id=i.source
 WHERE d.owner=NEW.owner AND d.reviewer=NEW.reviewer AND d.target=NEW.target AND d.template='hermes-pr-review'
 AND d.brief=json_extract(NEW.snapshot,'$.brief') AND json_extract(s.spec,'$.recipe')='pr-review'
 AND json_extract(d.snapshot,'$.evidence.complete')=1)
BEGIN SELECT RAISE(ABORT,'Select a complete GitHub PR revision to review'); END;
CREATE TRIGGER IF NOT EXISTS intake_issue_origin AFTER INSERT ON runs
WHEN json_extract(NEW.snapshot,'$.template_id')='hermes-coding'
BEGIN
 INSERT INTO coding_issue_origins(run,repository,number)
 SELECT NEW.id,json_extract(s.spec,'$.repository'),json_extract(d.snapshot,'$.evidence.issue_number')
 FROM intake_dispatch d JOIN intake_items i ON i.id=d.item JOIN intake_sources s ON s.id=i.source
 WHERE d.owner=NEW.owner AND d.brief=json_extract(NEW.snapshot,'$.brief')
 AND d.template='hermes-coding' AND d.reviewer=NEW.reviewer AND d.target=NEW.target
 AND json_extract(s.spec,'$.recipe')='issue-to-pr';
END;
CREATE TRIGGER IF NOT EXISTS intake_receipt AFTER INSERT ON runs
BEGIN
 UPDATE intake_dispatch SET run=NEW.id,error='' WHERE owner=NEW.owner
 AND brief=json_extract(NEW.snapshot,'$.brief') AND template=json_extract(NEW.snapshot,'$.template_id')
 AND reviewer=NEW.reviewer AND target=NEW.target AND run IS NULL;
END;
"""


@contextmanager
def db(path, *, write=True):
    if "FLYWHEEL_ORCHESTRATION_DSN" in os.environ:
        from db.shared import transaction
        authority = transaction()
    else:
        authority = nullcontext(path)
    with authority as current:
        conn = sqlite3.connect(current,timeout=10)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        finally:
            conn.close()


def next_due(spec, now):
    if not spec.get("daily"):
        return now+60*int(spec["minutes"])
    zone = ZoneInfo(spec["timezone"])
    local = datetime.fromtimestamp(now,zone)
    hh,mm = map(int,spec["daily"].split(":"))
    t = local.replace(hour=hh,minute=mm,second=0,microsecond=0)
    return int((t if t>local else t+timedelta(days=1)).timestamp())


WORKING_RULES = (
    "Working rules: do not run tests, suites, builds or repo imports inside the container - read, "
    "edit, exit; the reviewer runs tests outside. Verify the premise against the current base first. "
    "An empty diff is a failed run: if you conclude the work is already done, do not exit quietly, "
    "put that conclusion and the evidence for it in your final message. Before finishing, measure "
    "the final patch with `git diff --cached | wc -c` and trim until it is under 24,000 bytes. "
    "If the whole change cannot fit, submit the smallest complete part that does and say in the PR "
    "body which part you left out and why."
)


def _with_working_rules(text):
    return text if WORKING_RULES in text else text + "\n\n" + WORKING_RULES


def brief(s, r):
    evidence = {k:v for k,v in r["evidence"].items() if k not in ("regions","file_id","inputs","files")}
    text = (
        f'{r["title"]}\n\n{r["body"]}\n\nRepository: {s["repository"]}\n'
        f'Source: {r["link"] or r["key"]}\nRevision: {r["revision"]}\n'
        + json.dumps(evidence,ensure_ascii=False)
    )
    return _with_working_rules(text)


def issue_for_run(c, run_id, repository):
    """Keep an issue-bound run on its admitted repository across launcher restarts."""
    row = c.execute("SELECT repository,number FROM coding_issue_origins WHERE run=?", (run_id,)).fetchone()
    if row is None:
        return None
    if row["repository"].lower() != (repository or "").lower():
        raise ValueError("This issue run requires the original repository profile")
    return row["number"]


def identity(owner, spec, record):
    if spec.get("recipe")=="pr-review":
        return (owner,spec["family"],record["key"],record["revision"])
    material = [record["title"], record["body"], spec["repository"]]
    if spec["kind"] == "qmetry":
        material.append(record["evidence"])
    version = digest(material) if spec.get("on_change") else "first"
    return (owner, spec["family"], record["key"], version)


def admit(c, source, row, text, actor, *, automatic=False):
    spec = json.loads(source["spec"])
    r = json.loads(row["snapshot"])
    key = identity(source["owner"], spec, r)
    if c.execute("SELECT 1 FROM intake_holds WHERE (owner,family,canonical,version)=(?,?,?,?)", key).fetchone():
        if automatic:
            return False
        raise ValueError("Release the task hold before launching")
    request = str(uuid.uuid4())
    text = text.strip()
    # Manually edited briefs do not necessarily come from brief().
    full = _with_working_rules(text)+"\n\nBuild repository: "+spec["repository"]+"\nIntake receipt: "+request
    if not text or len(full.encode())>8000:
        raise ValueError("Scope the brief to fit 8,000 bytes including its receipt")
    existing = c.execute("SELECT id FROM intake_dispatch WHERE owner=? AND family=? AND canonical=? AND version=?",key).fetchone()
    if existing:
        state = "already admitted"
    else:
        target = spec["target"]
        if target!="central":
            target += "/"+source["owner"]
        c.execute("""INSERT INTO intake_dispatch(id,owner,family,canonical,version,item,template,
          reviewer,target,brief,snapshot,actor) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
          (request,*key,row["id"],spec["template"],spec["reviewer"],target,full,row["snapshot"],actor))
        state = "admitted"
    c.execute("UPDATE intake_items SET state=? WHERE id=?",(state,row["id"]))
    return True


def observe(c, source, records, upload=False, now=None):
    """Refresh source observations; the service admits queued items afterward."""
    now = int(time.time()) if now is None else now
    spec = json.loads(source["spec"])
    seen = set()
    for r in records:
        seen.add(r["key"])
        old = c.execute("SELECT * FROM intake_items WHERE source=? AND canonical=?",(source["id"],r["key"])).fetchone()
        snap = json.dumps(r,sort_keys=True,ensure_ascii=False)
        id_ = old["id"] if old else str(uuid.uuid4())
        if old and old["snapshot"]==snap and old["state"]!="out of scope":
            state = old["state"]
        elif not r["ready"]:
            state = "ineligible"
        elif not upload and (not source["initialized"] or (old and old["state"]=="baseline" and (spec.get("recipe")!="pr-review" or json.loads(old["snapshot"])["revision"]==r["revision"]))):
            state = "baseline"
        elif upload or not spec["automatic"] or not r["valid"] or not r["body"].strip() or len((brief(spec,r)+spec["repository"]).encode())>7920:
            state = "review"
        else:
            state = "queued"
        c.execute("""INSERT INTO intake_items VALUES(?,?,?,?,?,?) ON CONFLICT(source,canonical)
           DO UPDATE SET snapshot=excluded.snapshot,state=excluded.state,seen=excluded.seen""",
           (id_,source["id"],r["key"],snap,state,now))
    if not upload:
        for old in c.execute("SELECT id,canonical FROM intake_items WHERE source=?",(source["id"],)).fetchall():
            if old["canonical"] not in seen:
                c.execute("UPDATE intake_items SET state='out of scope' WHERE id=?",(old["id"],))
    c.execute("UPDATE intake_sources SET initialized=1,last_ok=?,due=?,error='',failures=0 WHERE id=?",
              (now,next_due(spec,now),source["id"]))
