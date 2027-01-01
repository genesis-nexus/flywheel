"""Central intake service used by both console gateways."""
import base64
import hmac
import json
import logging
import re
import os
import threading
from contextlib import nullcontext
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from runtime.private_files import write_private_json
from .connections import local_profile
from .github_repositories import REPOSITORY
from .files import extract
from .providers import collect, digest, item, RemoteError
from .board import INACTIVE, RUN_STAGE, cards
from .store import identity, SCHEMA, admit, brief, db, next_due, observe


PAUSE_FILE = Path(__file__).resolve().parents[1] / ".flywheel" / "PAUSE"
logger = logging.getLogger(__name__)


def holds_slot(item_state, run, status):
    """Whether a dispatch still counts against its source's max_in_flight."""
    if run is None:  # A pending receipt reserves its slot unless nobody will launch it.
        return item_state not in INACTIVE
    # Reuse the board's run-to-lane mapping; finished runs never count.
    stage = RUN_STAGE.get(status, ("blocked",))[0]
    if stage in ("done", "blocked"):
        return False
    # A queued or running run occupies the runner whatever happened to its item (closed,
    # ready label lost, out of scope, skipped or composed); releasing it would let a
    # second run share the seats. Only a run waiting on signoff can be let go.
    if stage != "review":
        return True
    return not (item_state == "ineligible" or item_state in INACTIVE)


def observe_source(c, source, rows, *, upload=False):
    """Record observations and admit eligible work in the same write transaction."""
    observe(c, source, rows, upload=upload)
    spec = json.loads(source["spec"])
    remaining = spec["cap"]
    issue_recipe = spec.get("recipe") == "issue-to-pr"
    if issue_recipe:
        statuses = c.execute("""SELECT d.run, r.status, i.state FROM intake_dispatch d
            JOIN intake_items i ON i.id=d.item
            LEFT JOIN runs r ON r.id=d.run AND r.owner=d.owner
            WHERE i.source=?""", (source["id"],))
        in_flight = sum(holds_slot(item_state, run, status) for run, status, item_state in statuses)
        remaining = min(remaining, spec.get("max_in_flight", 1) - in_flight)
    if remaining <= 0:
        return
    # GitHub issue numbers order creation, regardless of the provider's response order.
    queued = c.execute("""SELECT * FROM intake_items WHERE source=? AND state='queued'
        ORDER BY CASE WHEN ? THEN json_extract(snapshot,'$.evidence.issue_number') END, rowid""",
        (source["id"], issue_recipe)).fetchall()
    for row in queued:
        if admit(c, source, row, brief(spec, json.loads(row["snapshot"])), "automatic", automatic=True):
            remaining -= 1
            if remaining == 0:
                break


class Intake:
    def __init__(self, path, config, profiles, hub, issue_repository=None, connection_file=None):
        self.issue_repository = issue_repository
        self.path, self.users, self.profiles, self.hub = path, config["users"], profiles, hub
        self.connection_file = connection_file
        self.local_profiles = json.loads(connection_file.read_text()) if connection_file and connection_file.exists() else {}
        self.lock = threading.RLock()
        with db(path) as c:
            from runner.extensions import SCHEMA as EXTENSIONS
            c.executescript(SCHEMA + EXTENSIONS)

    def user(self, token, read_board=False):
        if "FLYWHEEL_IDENTITY_PROFILE" in os.environ:
            request = Request(self.hub + "/api/state", headers={"Authorization":"Bearer " + token})
            try:
                with urlopen(request, timeout=10) as response:
                    user = json.load(response)["user"]
            except OSError:
                raise PermissionError("Sign in with a valid credential") from None
            if read_board or user["role"] in ("admin","editor"):
                return user
            raise PermissionError("Sign in as an editor or administrator")
        for u in self.users:
            if hmac.compare_digest(u["token"].encode(),token.encode()) and (read_board or u["role"] in ("admin","editor")):
                return u
        raise PermissionError("Sign in as an editor or administrator")

    def audience(self, spec, owner):
        return {owner, spec["reviewer"]}

    def connection(self, source, transaction=None):
        s = json.loads(source["spec"])
        if s.get("recipe") in ("issue-to-pr","pr-review") and s["repository"].lower() != (self.issue_repository or "").lower():
            raise PermissionError("Restore the coding and publisher profiles for this repository")
        from enterprise.policy import connector
        with (nullcontext(transaction) if transaction is not None else db(self.path,write=False)) as conn:
            connector(conn,s)
        c = self.local_profiles.get(s["connection"]) or self.profiles.get(s["connection"],{})
        if s.get("recipe") in ("issue-to-pr","pr-review") and (c.get("provider") != "github" or
                not any(s["selector"].casefold() == repo.casefold() for repo in c.get("resources", []))):
            raise PermissionError("The GitHub connection no longer includes this repository")
        if source["owner"] not in c.get("owners",[]) or not self.audience(s,source["owner"])<=set(c.get("audience",[])):
            raise PermissionError("Connection access does not cover this workflow audience")
        return c

    def create(self, owner, s, preview):
        resource = s.get("resource_revision")
        review_recipe = s.get("kind") == "pr_review"
        issue_recipe = s.get("kind") == "issue_to_pr" or review_recipe
        if issue_recipe:
            if not self.issue_repository:
                raise ValueError("Configure the Hermes worker and GitHub publishing first")
            if s.get("target", "central") not in ("central", "local"):
                raise ValueError("Select a launcher-managed Hermes worker")
            label = s.get("ready", "flywheel-ready")
            if not isinstance(label, str) or not 1 <= len(label.strip()) <= 50:
                raise ValueError("Choose a ready label of 1 to 50 characters")
            default_cap = 1
            if not review_recipe:
                limit = s.get("max_in_flight", 1)
                if type(limit) is not int or limit < 1:
                    raise ValueError("Use a positive integer for the in-flight limit")
                default_cap = min(500, limit)
            s = {**s, "kind":"pulls" if review_recipe else "issues",
                 "template":"hermes-pr-review" if review_recipe else "hermes-coding",
                 "family":"github-pr-review" if review_recipe else "github-issue-to-pr",
                 "repository":self.issue_repository, "selector":self.issue_repository, "ready":label.strip(),
                 "target":s.get("target","central"), "on_change":False,
                 "cap":s.get("cap",default_cap), "automatic":s.get("automatic",True)}
        required = ("kind","template","reviewer","target","repository")
        if any(not isinstance(s.get(k),str) or not s[k].strip() for k in required):
            raise ValueError("Choose a source, workflow, reviewer, runner and repository")
        s = {k:v for k,v in s.items() if k in {*required,"family","selector","ready","connection",
             "criteria_field","status_field","project_fields","filters","minutes","cap","automatic","on_change","daily","timezone"}}
        for k in ("family","selector","ready","connection"):
            s.setdefault(k,"")
        if issue_recipe:
            s["recipe"] = "pr-review" if review_recipe else "issue-to-pr"
            if resource is not None:
                if not isinstance(resource, str) or not resource.strip():
                    raise ValueError("Choose a resource revision")
                s["resource_revision"] = resource
            if not review_recipe:
                s["max_in_flight"] = limit
        s["family"] = s["family"] or s["template"]
        s["minutes"] = int(s.get("minutes",15))
        s["cap"] = int(s.get("cap",10))
        s["automatic"] = s.get("automatic") is True
        s["on_change"] = s.get("on_change") is True
        if not (1<=s["cap"]<=500 and 1<=s["minutes"]<=10080):
            raise ValueError("Use a launch cap of 1–500 and an interval of 1–10,080 minutes")
        if s.get("daily") and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d",s["daily"]):
            raise ValueError("Use HH:MM for the daily pull")
        next_due(s,int(time.time()))
        kinds = {"upload","issues","pulls","projects","dependabot","scanning","qmetry","jira"}
        if s["kind"] not in kinds or s["target"] not in ("central","local","fargate"):
            raise ValueError("Unknown feed or runner")
        u = next(x for x in self.users if x["id"]==owner)
        if not u.get({"central":"central_token","local":"worker_token","fargate":"cloud_token"}[s["target"]]):
            raise ValueError("Runner unavailable")
        if not any(x["id"]==s["reviewer"] and x["role"]!="viewer" for x in self.users):
            raise ValueError("Reviewer unavailable")
        with db(self.path) as c:
            if not c.execute("SELECT 1 FROM templates WHERE id=?",(s["template"],)).fetchone():
                raise ValueError("Workflow unavailable")
            if issue_recipe and resource is not None and not c.execute(
                "SELECT 1 FROM resources WHERE revision=? AND kind=? AND NOT archived",
                (resource, "prompt" if review_recipe else "skill"),
            ).fetchone():
                raise ValueError("Expected a published resource of the correct kind")
            for old, in c.execute("SELECT spec FROM intake_sources WHERE owner=?",(owner,)):
                old = json.loads(old)
                if old["family"] != s["family"]:
                    continue
                fields = ("on_change","repository","target","reviewer")
                criteria_changed = (old.get("criteria_field") or "description") != (s.get("criteria_field") or "description")
                if criteria_changed or any(old.get(k)!=s.get(k) for k in fields):
                    raise ValueError("Align build mappings for this workflow family or choose a separate family")
        id_ = str(uuid.uuid4())
        src = dict(id=id_,owner=owner,spec=json.dumps(s),initialized=0)
        rows = []
        if s["kind"]!="upload":
            profile = self.connection(src)
            provider = s["kind"] if s["kind"] in ("jira","qmetry") else "github"
            if profile["provider"]!=provider:
                raise ValueError("Select a matching connection")
            rows = collect(profile,s)
        if preview:
            return {"matches":sum(x["ready"] for x in rows),"sample":[brief(s,x)[:8000] for x in rows if x["ready"]][:4],
                    "audience":sorted(self.audience(s,owner))}
        with self.lock, db(self.path) as c:
            if s["kind"] != "upload" and s["connection"] in self.local_profiles and self.connection(src, c) != profile:
                raise ValueError("The connection changed. Preview the source again.")
            c.execute("INSERT INTO intake_sources(id,owner,spec) VALUES(?,?,?)",(id_,owner,src["spec"]))
            observe_source(c,src,rows)
        return {"id":id_}

    def source(self,c,owner,id_):
        row = c.execute("SELECT * FROM intake_sources WHERE owner=? AND id=?",(owner,id_)).fetchone()
        if not row:
            raise PermissionError("Source unavailable")
        return row

    def wake_issues(self, delivery, repository, labels, recipe="issue-to-pr"):
        """Schedule an authoritative read. The webhook supplies no launch brief or credentials."""
        with db(self.path) as c:
            sources = c.execute("""SELECT id FROM intake_sources WHERE enabled
                AND json_extract(spec,'$.recipe')=?
                AND lower(json_extract(spec,'$.selector'))=lower(?)
                AND json_extract(spec,'$.ready') IN (SELECT value FROM json_each(?))""",
                (recipe,repository, json.dumps(labels))).fetchall()
            if not sources:
                return {"accepted":False}
            inserted = c.execute("INSERT OR IGNORE INTO intake_issue_deliveries VALUES(?,?)",
                                 (delivery, int(time.time()))).rowcount
            if inserted:
                c.executemany("""INSERT INTO intake_issue_wakes(source,delivery) VALUES(?,?)
                    ON CONFLICT(source) DO UPDATE SET delivery=excluded.delivery""",
                    [(row["id"], delivery) for row in sources])
        return {"accepted":True}

    def pull(self, owner, id_):
        with self.lock:
            with db(self.path) as c:
                src = self.source(c,owner,id_)
                if not src["enabled"] and json.loads(src["spec"]).get("recipe") == "issue-to-pr":
                    raise ValueError("Resume this source before pulling")
                wake = c.execute("SELECT delivery FROM intake_issue_wakes WHERE source=?", (id_,)).fetchone()
            if json.loads(src["spec"])["kind"]=="upload":
                raise ValueError("Select a file to import")
            try:
                rows = collect(self.connection(src),json.loads(src["spec"]))
                with db(self.path) as c:
                    observe_source(c,src,rows)
                    if wake:
                        c.execute("DELETE FROM intake_issue_wakes WHERE source=? AND delivery=?", (id_,wake[0]))
            except Exception as e:
                invalid = isinstance(e,RemoteError) and e.status==401
                delay = max(getattr(e,"retry",0),min(3600,60*2**min(6,src["failures"])))
                with db(self.path) as c:
                    c.execute("""UPDATE intake_sources SET failures=failures+1,error=?,due=?,
                    enabled=CASE WHEN ? THEN 0 ELSE enabled END WHERE id=?""",
                    (self.message(e),int(time.time())+delay,invalid,id_))
                raise
        return {"seen":len(rows)}

    @staticmethod
    def message(e):
        if isinstance(e,(ValueError,PermissionError)) and not isinstance(e,json.JSONDecodeError):
            return str(e)[:200]
        if isinstance(e,ImportError):
            return "Install the intake file-reader dependencies"
        return "Read failed. Check the connection, file format and field mappings."

    def dispatch(self):
        with self.lock:
            with db(self.path) as c:
                pending = c.execute("""SELECT d.*,s.spec,s.enabled,i.state item_state FROM intake_dispatch d
                JOIN intake_items i ON i.id=d.item JOIN intake_sources s ON s.id=i.source
                WHERE s.enabled AND run IS NULL AND d.error='' ORDER BY d.rowid LIMIT 50""").fetchall()
            for d in pending:
                if not d["enabled"]:
                    continue
                if os.environ.get("FLYWHEEL_PAUSE") == "1" or PAUSE_FILE.exists():
                    logger.warning("Intake dispatch paused; skipping new launches")
                    return
                try:
                    s = json.loads(d["spec"])
                    u = next(x for x in self.users if x["id"]==d["owner"] and x["role"] in ("editor","admin"))
                    if s["kind"]!="upload":
                        self.connection(d)
                    if d["item_state"] in ("ineligible","out of scope"):
                        with db(self.path) as c:
                            c.execute("DELETE FROM intake_dispatch WHERE id=? AND run IS NULL",(d["id"],))
                        continue
                    body = {k:d[k] for k in ("reviewer","brief")}
                    body.update(template_id=d["template"],target=s["target"])
                    if "resource_revision" in s:
                        body["resource_revision"] = s["resource_revision"]
                    token = u["token"]
                    if "FLYWHEEL_IDENTITY_PROFILE" in os.environ:
                        # Operator-provisioned, rotating issuer token for this service subject.
                        token = (Path(os.environ["FLYWHEEL_INTAKE_TOKENS"]) / u["id"]).read_text().strip()
                        with urlopen(Request(self.hub+"/api/state",headers={"Authorization":"Bearer "+token}), timeout=10) as identity:
                            if json.load(identity)["user"]["id"] != d["owner"]:
                                raise PermissionError("Source identity unavailable")
                    req = Request(self.hub+"/api/runs",json.dumps(body).encode(),headers={
                        "Content-Type":"application/json","Authorization":"Bearer "+token})
                    with urlopen(req,timeout=10) as r:
                        r.read()
                except (HTTPError,PermissionError,StopIteration) as e:
                    with db(self.path) as c:
                        c.execute("UPDATE intake_dispatch SET error=? WHERE id=? AND run IS NULL",
                                  ("Launch unavailable. Check permissions, adapter and runner, then retry.",d["id"]))
                except OSError:
                    break  # Uncertain response. The receipt trigger handles retry.

    def scheduler(self, stop):
        while not stop.wait(1):
            try:
                with db(self.path) as c:
                    due = c.execute("""SELECT owner,id FROM intake_sources WHERE enabled AND (due<=? OR
                        (failures=0 AND id IN (SELECT source FROM intake_issue_wakes)))
                        AND json_extract(spec,'$.kind')!='upload' ORDER BY due LIMIT 10""",(int(time.time()),)).fetchall()
                for src in due:
                    try:
                        self.pull(*src)
                    except Exception:
                        pass  # pull records its error and next retry
                self.dispatch()
            except Exception:
                stop.wait(3)

    def board(self, user):
        with db(self.path, write=False) as c:
            return cards(c,user)

    def state(self, owner):
        with db(self.path) as c:
            sources = [{**dict(x),"spec":json.loads(x["spec"])} for x in c.execute("SELECT * FROM intake_sources WHERE owner=? ORDER BY rowid DESC",(owner,))]
            held = {tuple(row[:4]):row[4] for row in c.execute(
                "SELECT owner,family,canonical,version,reason FROM intake_holds WHERE owner=?", (owner,))}
            items = []
            for x in c.execute("""SELECT i.*,s.spec FROM intake_items i JOIN intake_sources s ON s.id=i.source
            WHERE s.owner=? ORDER BY i.seen DESC,i.rowid DESC""",(owner,)):
                r,s = json.loads(x["snapshot"]),json.loads(x["spec"])
                items.append(dict(id=x["id"],source=x["source"],title=r["title"],state=x["state"],revision=digest_snapshot(x["snapshot"]),
                             brief=brief(s,r),evidence=r["evidence"],key=r["key"],hold=held.get(identity(owner,s,r))))
            runs = [dict(x) for x in c.execute("SELECT id,item,canonical,run,error,actor,brief,snapshot FROM intake_dispatch WHERE owner=? ORDER BY rowid DESC",(owner,))]
        return {"issue_repository":self.issue_repository,"sources":sources,"items":items,"runs":runs,
                "connections":self.connections(owner),"manage_connections":self.connection_file is not None}

    def connections(self, owner):
        connections = [{"name":key, **{field:profile[field] for field in ("provider","resources","projects","audience")
                                       if field in profile}}
                       for key, profile in self.profiles.items() if owner in profile.get("owners", [])]
        for key, profile in self.local_profiles.items():
            if owner in profile["owners"]:
                connections.append({"name":key, **{field:profile[field] for field in
                    ("provider", "label", "resources", "site", "email", "cloud_id", "projects", "audience",
                     "auth_method", "app_id", "discovered")
                    if field in profile}})
        return connections

    def repositories(self, owner):
        return sorted({repo for c in self.connections(owner) if c["provider"] == "github"
                       for repo in c.get("resources", []) if REPOSITORY.fullmatch(repo)}, key=str.casefold)

    def save_connection(self, owner, data):
        if self.connection_file is None:
            raise PermissionError("Connections are managed by your workspace operator")
        name = data.get("id")
        previous = {}
        if name is not None:
            if not isinstance(name, str):
                raise ValueError("Choose a saved connection")
            previous = self.local_profiles.get(name, {})
            if owner not in previous.get("owners", []):
                raise PermissionError("Choose one of your saved connections")
        else:
            name = str(uuid.uuid4())
        profile = local_profile(owner, data, self.users, previous)
        with self.lock:
            if self.local_profiles.get(name, {}) != previous:
                raise ValueError("This connection changed. Reopen it before saving.")
            if not data.get("name", "").strip():
                labels = {c["label"] for key,c in self.local_profiles.items() if key != name and owner in c["owners"]}
                base = profile["label"]
                number = 1
                while profile["label"] in labels:
                    number += 1
                    profile["label"] = f"{base} ({number})"
            if previous and profile.get("site") != previous.get("site"):
                with db(self.path, write=False) as c:
                    if c.execute("SELECT 1 FROM intake_sources WHERE json_extract(spec,'$.connection')=?",
                                 (name,)).fetchone():
                        raise ValueError("Add a new connection to use a different Jira site")
            updated = {**self.local_profiles, name:profile}
            write_private_json(self.connection_file, updated)
            self.local_profiles = updated
        return {"name":name}

    def action(self, owner, action, data):
        if action == "save-connection":
            return self.save_connection(owner, data)
        if action in ("preview","create"):
            return self.create(owner,data,action=="preview")
        if action=="pull":
            return self.pull(owner,data["source"])
        if action=="upload":
            with db(self.path) as c:
                src = self.source(c,owner,data["source"])
                if json.loads(src["spec"])["kind"]!="upload" or not src["enabled"]:
                    raise ValueError("Select an enabled upload source")
            raw = base64.b64decode(data["bytes"],validate=True)
            name = Path(data["name"]).name
            h,rows = extract(name,raw,data.get("options",{}),src["id"])
            with db(self.path) as c:
                src = self.source(c,owner,data["source"])
                if not src["enabled"]:
                    raise ValueError("This source is paused")
                c.execute("INSERT OR IGNORE INTO intake_files VALUES(?,?,?,?)",(owner,h,name,raw))
                observe_source(c,src,rows,upload=True)
            return {"candidates":len(rows)}
        with self.lock, db(self.path) as c:
            src = self.source(c,owner,data["source"])
            s = json.loads(src["spec"])
            if action=="toggle":
                c.execute("UPDATE intake_sources SET enabled=1-enabled WHERE id=?",(src["id"],))
            elif action in ("hold","release"):
                row = c.execute("SELECT * FROM intake_items WHERE id=? AND source=?",(data["id"],src["id"])).fetchone()
                if not row or digest_snapshot(row["snapshot"]) != data.get("revision"):
                    raise ValueError("Task changed. Refresh the board")
                key = identity(owner,s,json.loads(row["snapshot"]))
                if c.execute("SELECT 1 FROM intake_dispatch WHERE (owner,family,canonical,version)=(?,?,?,?)",key).fetchone():
                    raise ValueError("This task has already been admitted")
                if action=="hold":
                    reason = data.get("reason","").strip()
                    if not 1<=len(reason)<=500 or row["state"] not in ("baseline","ineligible","queued","review"):
                        raise ValueError("Choose an open task and enter a hold reason of up to 500 characters")
                    if not c.execute("INSERT OR IGNORE INTO intake_holds VALUES(?,?,?,?,?)",(*key,reason)).rowcount:
                        raise ValueError("This task is already on hold")
                elif not c.execute("DELETE FROM intake_holds WHERE (owner,family,canonical,version)=(?,?,?,?)",key).rowcount:
                    raise ValueError("This hold has already been released")
            elif action=="file":
                row = c.execute("SELECT name,bytes FROM intake_files WHERE owner=? AND hash=?",(owner,data["hash"])).fetchone()
                if not row:
                    raise ValueError("Evidence unavailable")
                return {"name":row["name"],"bytes":base64.b64encode(row["bytes"]).decode()}
            elif action=="compose":
                if s["kind"]!="upload" or not src["enabled"]:
                    raise ValueError("Compose items from an enabled upload source")
                selected = data.get("items",[])
                parts = data.get("parts",[])
                if not 1<=len(selected)<=30 or not 1<=len(parts)<=30:
                    raise ValueError("Choose 1–30 inputs and 1–30 draft briefs")
                originals = []
                for ref in selected:
                    row = c.execute("SELECT * FROM intake_items WHERE id=? AND source=? AND state='review'",
                                    (ref["id"],src["id"])).fetchone()
                    if not row or digest_snapshot(row["snapshot"])!=ref["revision"]:
                        raise ValueError("An input changed. Refresh and review again")
                    original = json.loads(row["snapshot"])
                    if c.execute("SELECT 1 FROM intake_holds WHERE (owner,family,canonical,version)=(?,?,?,?)",
                                 identity(owner,s,original)).fetchone():
                        raise ValueError("Release the task hold before changing this candidate")
                    originals.append(original)
                    c.execute("UPDATE intake_items SET state='composed' WHERE id=?",(row["id"],))
                drafts = []
                for index, part in enumerate(parts):
                    if not isinstance(part,str) or not part.strip():
                        raise ValueError("Each draft needs a brief")
                    composition_key = digest([[(o["key"],o["revision"]) for o in originals],index,part])
                    evidence = {"inputs":[{"key":o["key"],"revision":o["revision"],"location":o["link"],
                                           "title":o["title"],"body":o["body"],"evidence":o["evidence"]} for o in originals]}
                    drafts.append(item("composition:"+composition_key,part.splitlines()[0][:160],part,True,
                                       "Reviewed upload selection",composition_key,evidence))
                observe_source(c,src,drafts,upload=True)
            elif action=="retry":
                c.execute("""UPDATE intake_dispatch SET error='' WHERE id=? AND owner=? AND run IS NULL
                AND item IN (SELECT id FROM intake_items WHERE source=?)""",(data["id"],owner,src["id"]))
            elif action in ("accept","skip"):
                row = c.execute("SELECT * FROM intake_items WHERE id=? AND source=?",(data["id"],src["id"])).fetchone()
                if not row or row["state"] not in ("review","baseline","queued") or digest_snapshot(row["snapshot"])!=data["revision"]:
                    raise ValueError("This candidate changed. Refresh and review again.")
                if action=="skip" and c.execute("SELECT 1 FROM intake_holds WHERE (owner,family,canonical,version)=(?,?,?,?)",
                                                identity(owner,s,json.loads(row["snapshot"]))).fetchone():
                    raise ValueError("Release the task hold before skipping")
                if action=="skip":
                    c.execute("UPDATE intake_items SET state='skipped' WHERE id=?",(row["id"],))
                else:
                    if not src["enabled"]:
                        raise ValueError("Resume this source before launching")
                    if s["kind"]!="upload":
                        self.connection(src,c)
                    captured = json.loads(row["snapshot"])
                    if (not captured["valid"] or not captured["body"].strip()) and data["brief"].strip()==brief(s,captured).strip():
                        raise ValueError("Add the missing criteria or build context to the brief before launch")
                    admit(c,src,row,data["brief"],owner)
            else:
                raise ValueError("Unknown action")
        return {"saved":True}


def digest_snapshot(s):
    from hashlib import sha256
    return sha256(s.encode()).hexdigest()
