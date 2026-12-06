"""Single-organization policies pinned transactionally to Hermes workflow runs."""
import hashlib
import json
import re
import time
from intake.store import db

LISTS = {"models","model_urls","hermes_images","verifier_images","networks","checks","engines","targets","reviewers","connections"}
NUMS = {"approvals","budget_cents","retention_days"}
TEMPLATES = ("hermes-coding","hermes-pr-review")
SCHEMA = """
CREATE TABLE IF NOT EXISTS organization_automation(singleton INTEGER PRIMARY KEY CHECK(singleton=1),principal TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS organization_publish_retry(run TEXT PRIMARY KEY,attempts INTEGER,due INTEGER,terminal INTEGER,error TEXT);
CREATE TABLE IF NOT EXISTS organization_versions(
 id TEXT PRIMARY KEY, document TEXT NOT NULL, effective TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS organization_active(
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), version TEXT NOT NULL, repository TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS organization_runs(
 run TEXT PRIMARY KEY, version TEXT NOT NULL, repository TEXT NOT NULL, policy TEXT NOT NULL, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS organization_endorsements(
 run TEXT NOT NULL, attempt INTEGER NOT NULL, evidence TEXT NOT NULL, reviewer TEXT NOT NULL, at INTEGER NOT NULL,
 PRIMARY KEY(run,attempt,evidence,reviewer));
CREATE TABLE IF NOT EXISTS organization_audit(
 id INTEGER PRIMARY KEY, at INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
 run TEXT, version TEXT NOT NULL, detail TEXT NOT NULL);
CREATE TRIGGER IF NOT EXISTS organization_admit AFTER INSERT ON runs
WHEN EXISTS(SELECT 1 FROM organization_active)
BEGIN
 INSERT INTO organization_runs(run,version,repository,policy,created)
 SELECT NEW.id,a.version,a.repository,v.effective,unixepoch()
 FROM organization_active a JOIN organization_versions v ON v.id=a.version
 WHERE json_extract(NEW.snapshot,'$.template_id') IN ('hermes-coding','hermes-pr-review')
 AND (SELECT count(*) FROM json_each(v.effective,'$.reviewers') WHERE value!=NEW.owner)>=json_extract(v.effective,'$.approvals')
 AND (json_extract(NEW.snapshot,'$.template_id')!='hermes-coding' OR json_extract(v.effective,'$.approvals')>0
      OR NEW.reviewer=(SELECT principal FROM organization_automation WHERE singleton=1))
 AND (NEW.reviewer!=COALESCE((SELECT principal FROM organization_automation WHERE singleton=1),'') OR
      (json_extract(NEW.snapshot,'$.template_id')='hermes-coding' AND json_extract(v.effective,'$.approvals')=0))
 AND NEW.reviewer!=NEW.owner
 AND NEW.reviewer IN (SELECT value FROM json_each(v.effective,'$.reviewers'))
 AND (CASE WHEN NEW.target='central' THEN 'central' WHEN NEW.target='local/'||NEW.owner THEN 'local' END)
 IN (SELECT value FROM json_each(v.effective,'$.targets'))
 AND json_extract(NEW.snapshot,'$.workflow.budget_cents') <= json_extract(v.effective,'$.budget_cents');
 SELECT CASE WHEN NOT EXISTS(SELECT 1 FROM organization_runs WHERE run=NEW.id)
   THEN RAISE(ABORT,'Organization policy denied the workflow, reviewer, target or budget') END;
 INSERT INTO organization_audit(at,actor,action,run,version,detail)
 SELECT unixepoch(),NEW.owner,'admitted',NEW.id,version,'{}' FROM organization_runs WHERE run=NEW.id;
END;
CREATE TRIGGER IF NOT EXISTS organization_state AFTER UPDATE OF status ON runs
WHEN NEW.status!=OLD.status
BEGIN
 INSERT INTO organization_audit(at,actor,action,run,version,detail)
 SELECT unixepoch(),'hub',NEW.status,NEW.id,version,json_object('attempt',json_extract(NEW.snapshot,'$.attempt'))
 FROM organization_runs WHERE run=NEW.id;
END;
"""


def encode(value):
    return json.dumps(value,sort_keys=True,separators=(",",":"),allow_nan=False)


def validate_rules(rules, partial=False):
    if not isinstance(rules,dict) or set(rules)-(LISTS|NUMS) or not partial and set(rules)!=LISTS|NUMS:
        raise ValueError("Organization policy has missing or unknown rules")
    for key,values in rules.items():
        if key in LISTS:
            if (not isinstance(values,list) or not values or any(not isinstance(v,str) or not v for v in values)
                    or len(set(values))!=len(values)):
                raise ValueError("Expected a nonempty list of unique values for "+key)
        elif type(values) is not int or values < (0 if key=="approvals" else 1):
            raise ValueError("Invalid integer limit for "+key)
    if not set(rules.get("engines",[])) <= {"docker","podman"} or not set(rules.get("targets",[])) <= {"local","central"}:
        raise ValueError("Unsupported engine or worker target")
    for key in ("hermes_images","verifier_images"):
        if any(not re.fullmatch(r"(?:[A-Za-z0-9/_.:-]+@)?sha256:[0-9a-f]{64}",v) for v in rules.get(key,[])):
            raise ValueError("Pin corporate container images by immutable digest")
    if rules.get("approvals",1)>2 or rules.get("retention_days",1)>3650:
        raise ValueError("Unsupported approval count or retention period")


def resolve(document, repository):
    if not isinstance(document,dict) or set(document)!={"organization","defaults","repositories"}:
        raise ValueError("Expected organization, defaults and repositories")
    if not isinstance(document["organization"],str) or not re.fullmatch(r"[\w.-]{1,80}",document["organization"]):
        raise ValueError("Invalid organization")
    defaults,overrides=document["defaults"],document["repositories"]
    validate_rules(defaults)
    if not isinstance(overrides,dict) or repository not in overrides:
        raise ValueError("Repository is outside the organization profile")
    for name,override in overrides.items():
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",name):
            raise ValueError("Invalid repository")
        validate_rules(override,partial=True)
        for key,value in override.items():
            if key in LISTS:
                allowed=set(value)<=set(defaults[key])
            elif key=="approvals":
                allowed=value>=defaults[key]
            else:
                allowed=value<=defaults[key]
            if not allowed:
                raise ValueError("Repository cannot weaken "+key)
        selected={**defaults,**override}
        if len(selected["reviewers"]) < selected["approvals"]:
            raise ValueError("Too few distinct reviewers for the approval policy")
    return {**defaults,**overrides[repository]}


def check_worker(policy,profile):
    for key,value in (("models",profile["model"]),("model_urls",profile["base_url"]),
                      ("hermes_images",profile["hermes_image"]),("verifier_images",profile["verifier_image"]),("checks",profile["check"]),("networks",profile["network"]),
                      ("engines",profile.get("container_engine","docker"))):
        if value not in policy[key]:
            raise PermissionError("Worker profile is outside the approved "+key)


def initialize(path):
    with db(path) as c:
        c.executescript(SCHEMA)


def audit(c,actor,action,version,detail,run=None):
    c.execute("INSERT INTO organization_audit(at,actor,action,run,version,detail) VALUES(?,?,?,?,?,?)",
              (int(time.time()),actor,action,run,version,encode(detail)))


def activate(path,document,profile,actor,expected=None):
    repo=profile["repository"]
    effective=resolve(document,repo)
    check_worker(effective,profile)
    version=hashlib.sha256(encode([repo,document]).encode()).hexdigest()
    with db(path) as c:
        if effective["approvals"]==0:
            bot=c.execute("SELECT principal FROM organization_automation WHERE singleton=1").fetchone()
            if not bot or bot[0] not in effective["reviewers"]:
                raise ValueError("Tests-only publication requires an explicitly configured service reviewer")
        current=c.execute("SELECT version FROM organization_active").fetchone()
        if expected is not None and (current[0] if current else "")!=expected:
            raise ValueError("The active organization profile changed. Refresh first.")
        if current and current[0]==version:
            return version
        if current:
            prior=json.loads(c.execute("SELECT document FROM organization_versions WHERE id=?", (current[0],)).fetchone()[0])
            if prior["organization"]!=document["organization"]:
                raise ValueError("Use a separate workspace for another organization")
        c.execute("INSERT OR IGNORE INTO organization_versions VALUES(?,?,?,?)",
                  (version,encode(document),encode(effective),int(time.time())))
        c.execute("INSERT OR REPLACE INTO organization_active VALUES(1,?,?)",(version,repo))
        audit(c,actor,"activate",version,{"previous":current[0] if current else None})
    return version


def active(c):
    return c.execute("""SELECT a.version,a.repository,v.effective FROM organization_active a
        JOIN organization_versions v ON v.id=a.version""").fetchone()


def bound(c,rid):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='organization_active'").fetchone():
        return None
    if not active(c):
        return None
    row=c.execute("SELECT * FROM organization_runs WHERE run=?",(rid,)).fetchone()
    if not row:
        raise PermissionError("Start a new run under the active organization policy")
    return row


def authorize_worker(path,rid,profile):
    with db(path,write=False) as c:
        binding=bound(c,rid)
        if binding:
            if binding["repository"]!=profile["repository"]:
                raise PermissionError("Worker repository differs from the run policy")
            check_worker(json.loads(binding["policy"]),profile)


def authorize_publish(c,rid,user,approval,candidate):
    binding=bound(c,rid)
    if not binding:
        return
    rules=json.loads(binding["policy"])
    if (candidate["repository"]!=binding["repository"] or user["id"] not in rules["reviewers"]
            or user["id"]!=approval["reviewer"]):
        raise PermissionError("Publication requires the pinned repository and reviewer")
    people={approval["reviewer"]}
    people.update(row[0] for row in c.execute("SELECT reviewer FROM organization_endorsements WHERE run=? AND attempt=? AND evidence=?",
                  (rid,approval["attempt"],approval["evidence_id"])))
    if len(people.intersection(rules["reviewers"]))<rules["approvals"]:
        raise PermissionError("Another authorized reviewer must endorse this exact candidate")


def pending(path,user):
    with db(path,write=False) as c:
        rows=c.execute("""SELECT b.run,b.version,b.repository,s.attempt,s.evidence_id FROM organization_runs b
            JOIN coding_signoffs s ON s.run=b.run JOIN runs r ON r.id=b.run
            WHERE r.status='completed' AND r.owner!=? AND s.reviewer!=? AND NOT EXISTS(SELECT 1 FROM organization_expired x WHERE x.run=b.run) AND s.evidence_id IS NOT NULL
            AND json_extract(b.policy,'$.approvals')=2 AND ? IN (SELECT value FROM json_each(b.policy,'$.reviewers'))
            AND NOT EXISTS(SELECT 1 FROM organization_endorsements e WHERE e.run=b.run
            AND e.evidence=s.evidence_id AND e.attempt=s.attempt AND e.reviewer=?)
            ORDER BY b.created DESC""",(user,user,user,user))
        return [dict(row) for row in rows]


def endorsement(path,user,rid,expected=None):
    from runner.sessions import evidence_id
    with db(path) as c:
        binding=bound(c,rid)
        run=c.execute("SELECT owner,reviewer,status,snapshot FROM runs WHERE id=?", (rid,)).fetchone()
        if not binding or not run:
            raise PermissionError("Review unavailable")
        rules=json.loads(binding["policy"])
        if (rules["approvals"]!=2 or user not in rules["reviewers"] or user in (run["owner"],run["reviewer"])
                or run["status"]!="completed"):
            raise PermissionError("Independent approval is unavailable")
        sign=c.execute("SELECT * FROM coding_signoffs WHERE run=?", (rid,)).fetchone()
        if not sign:
            raise ValueError("Missing first approval")
        row=c.execute("SELECT candidate FROM coding_attempts WHERE run=? AND attempt=?", (rid,sign["attempt"])).fetchone()
        raw=json.loads(run["snapshot"]);candidate=json.loads(row[0]) if row and row[0] else {}
        proof=evidence_id(candidate)
        if (raw["attempt"]!=sign["attempt"] or not candidate.get("passed") or proof!=sign["evidence_id"] or
                raw["artifacts"][sign["ordinal"]]["artifact"].get("verification_id")!=proof):
            raise ValueError("Approved evidence changed")
        if expected is None:
            return dict(candidate=candidate,evidence=proof,attempt=sign["attempt"],version=binding["version"])
        if expected!={"evidence":proof,"attempt":sign["attempt"]}:
            raise ValueError("Candidate changed. Inspect it again.")
        inserted=c.execute("INSERT OR IGNORE INTO organization_endorsements VALUES(?,?,?,?,?)",
                           (rid,sign["attempt"],proof,user,int(time.time()))).rowcount
        if inserted:
            audit(c,user,"endorse",binding["version"],{"evidence":proof},rid)
        return {"endorsed":True}


def connector(c,spec):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='organization_active'").fetchone():
        return
    row=active(c)
    if row and (spec["repository"]!=row["repository"] or spec["connection"] not in json.loads(row["effective"])["connections"]):
        raise PermissionError("This connector or repository is outside the organization policy")


def audit_page(c,after):
    rows=c.execute("SELECT * FROM organization_audit WHERE id>? ORDER BY id LIMIT 500",(after,)).fetchall()
    return {"events":[dict(r) for r in rows],"next":rows[-1]["id"] if rows else after}


def retention(path,apply=False,now=None,job_store=None):
    """Expire terminal run evidence and audit entries. Preserve outcomes, decisions and profile history."""
    now=int(time.time()) if now is None else now
    with db(path) as c:
        if job_store:
            c.execute("ATTACH DATABASE ? AS receipts",(str(job_store),))
        runs=c.execute("""SELECT r.id,r.snapshot,b.version FROM runs r JOIN organization_runs b ON b.run=r.id
            WHERE r.status IN ('completed','cancelled','failed','rejected','budget_blocked')
            AND COALESCE((SELECT max(e.at) FROM organization_audit e WHERE e.run=b.run),b.created)
               <= ?-86400*json_extract(b.policy,'$.retention_days')
            AND NOT EXISTS(SELECT 1 FROM coding_publications p WHERE p.run=r.id AND p.number IS NULL)
            AND NOT EXISTS(SELECT 1 FROM organization_expired x WHERE x.run=r.id)""",(now,)).fetchall()
        expired_audit="""FROM organization_audit a JOIN organization_versions v ON v.id=a.version
                         WHERE a.at<=?-86400*json_extract(v.effective,'$.retention_days')"""
        rows=c.execute("SELECT count(*) "+expired_audit,(now,)).fetchone()[0]
        if apply:
            if not job_store or not c.execute("SELECT 1 FROM receipts.sqlite_master WHERE name='coding_jobs'").fetchone():
                raise ValueError("Supply the coding worker receipt database before expiring evidence")
            for row in runs:
                rid=row["id"];snapshot=json.loads(row["snapshot"])
                snapshot.update(brief="[expired]",feedback="",artifacts=[],grades=[],events=[])
                snapshot.pop("revision_request", None)
                snapshot.pop("check_routes", None)
                c.execute("UPDATE runs SET snapshot=? WHERE id=?",(encode(snapshot),rid))
                for table in ("coding_events","coding_attempts","organization_endorsements"):
                    c.execute(f"DELETE FROM {table} WHERE run=?",(rid,))
                for table in ("hermes_activity","hermes_run_extensions","browser_captures"):
                    if c.execute("SELECT 1 FROM sqlite_schema WHERE name=?",(table,)).fetchone():
                        c.execute(f"DELETE FROM {table} WHERE run=?",(rid,))
                for receipt in c.execute("SELECT id,item,snapshot FROM intake_dispatch WHERE run=?", (rid,)).fetchall():
                    before=receipt["snapshot"]
                    record=json.loads(before)
                    record.update(title="[expired]",body="",evidence={},valid=False)
                    redacted=encode(record)
                    c.execute("UPDATE intake_dispatch SET brief=?,snapshot=? WHERE id=?",("[expired] "+rid,redacted,receipt["id"]))
                    c.execute("UPDATE intake_items SET snapshot=? WHERE id=? AND snapshot=?",
                              (redacted,receipt["item"],before))
                c.execute("INSERT INTO organization_expired VALUES(?,?)",(rid,now))
                audit(c,"retention","expired",row["version"],{},rid)
            c.execute("DELETE FROM receipts.coding_jobs WHERE lease IN (SELECT l.lease FROM organization_leases l JOIN organization_expired x ON x.run=l.run)")
            c.execute("DELETE FROM organization_audit WHERE id IN (SELECT a.id "+expired_audit+")",(now,))
        return {"runs":len(runs),"audit_events":rows,"applied":apply}


SCHEMA += """
CREATE TRIGGER IF NOT EXISTS organization_signoff AFTER INSERT ON coding_signoffs
WHEN EXISTS(SELECT 1 FROM organization_runs WHERE run=NEW.run)
BEGIN
 INSERT INTO organization_audit(at,actor,action,run,version,detail)
 SELECT unixepoch(),NEW.reviewer,'approve',NEW.run,version,json_object('attempt',NEW.attempt,'evidence',NEW.evidence_id)
 FROM organization_runs WHERE run=NEW.run;
END;
CREATE TABLE IF NOT EXISTS organization_expired(run TEXT PRIMARY KEY, at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS organization_leases(run TEXT NOT NULL,lease TEXT PRIMARY KEY);
CREATE TRIGGER IF NOT EXISTS organization_lease AFTER UPDATE OF snapshot ON runs
WHEN json_extract(NEW.snapshot,'$.lease.id') IS NOT NULL
AND EXISTS(SELECT 1 FROM organization_runs WHERE run=NEW.id)
BEGIN
 INSERT OR IGNORE INTO organization_leases VALUES(NEW.id,json_extract(NEW.snapshot,'$.lease.id'));
END;
CREATE TRIGGER IF NOT EXISTS organization_source AFTER INSERT ON runs
WHEN EXISTS(SELECT 1 FROM organization_active)
BEGIN
 SELECT CASE WHEN NOT EXISTS(
 SELECT 1 FROM organization_active a JOIN organization_versions v ON v.id=a.version
 WHERE EXISTS(SELECT 1 FROM intake_dispatch d JOIN intake_items i ON i.id=d.item
 JOIN intake_sources s ON s.id=i.source WHERE d.owner=NEW.owner AND d.brief=json_extract(NEW.snapshot,'$.brief')
 AND d.reviewer=NEW.reviewer AND d.target=NEW.target AND d.template=json_extract(NEW.snapshot,'$.template_id')
 AND json_extract(s.spec,'$.repository')=a.repository
 AND json_extract(s.spec,'$.connection') IN (SELECT value FROM json_each(v.effective,'$.connections')))
 OR ('manual' IN (SELECT value FROM json_each(v.effective,'$.connections')) AND NOT EXISTS(
 SELECT 1 FROM intake_dispatch d WHERE d.owner=NEW.owner AND d.brief=json_extract(NEW.snapshot,'$.brief'))))
 THEN RAISE(ABORT,'Organization policy denied this source') END;
END;
"""
