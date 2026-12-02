"""Transactional capacity and accounting for the owner-scoped Fargate dispatcher."""
import hashlib
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
from intake.store import db

SCHEMA="""
CREATE TABLE IF NOT EXISTS ecs_fleets(cluster TEXT PRIMARY KEY, slots INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS ecs_capacity(
 token TEXT PRIMARY KEY,cluster TEXT NOT NULL,owner TEXT NOT NULL,run TEXT NOT NULL,step TEXT NOT NULL,
 generation INTEGER NOT NULL,queued INTEGER NOT NULL,created INTEGER NOT NULL,state TEXT NOT NULL,request TEXT NOT NULL,
 arn TEXT,launched INTEGER,stopped INTEGER,claimed_until INTEGER NOT NULL DEFAULT 0,
 UNIQUE(cluster,owner,run,step,generation));
CREATE INDEX IF NOT EXISTS ecs_active ON ecs_capacity(cluster,state);
CREATE TABLE IF NOT EXISTS ecs_usage(
 owner TEXT NOT NULL,kind TEXT NOT NULL,record TEXT NOT NULL,token TEXT NOT NULL,cents INTEGER NOT NULL,
 PRIMARY KEY(owner,kind,record));
"""


class Capacity:
    def __init__(self,path,config):
        self.path,self.config=path,config
        self.cluster,self.owner=config["cluster"],config["owner"]
        self.limit=int(config["physical_slots"])
        if not self.cluster or not self.owner or self.limit<1 or not 1<=config.get("max_starts",2)<=8:
            raise ValueError("Invalid fleet limits")
        with db(path) as c:
            c.executescript(SCHEMA)
        with db(path) as c:
            c.execute("INSERT OR IGNORE INTO ecs_fleets VALUES (?,?)",(self.cluster,self.limit))
            if c.execute("SELECT slots FROM ecs_fleets WHERE cluster=?",(self.cluster,)).fetchone()[0]!=self.limit:
                raise ValueError("Reconcile the shared fleet limit before applying")

    def reserve(self,job,template,now):
        if job["owner"]!=self.owner:
            raise ValueError("Owner mismatch")
        step=f"{job['attempt']}/{job['cursor']}"
        with db(self.path) as c:
            key=(self.cluster,self.owner,job["id"],step)
            last=c.execute("""SELECT * FROM ecs_capacity WHERE cluster=? AND owner=? AND run=? AND step=?
                              ORDER BY generation DESC LIMIT 1""",key).fetchone()
            if last and last["state"]!="stopped":
                return last["token"]
            generation=last["generation"]+1 if last else 1
            if generation>self.config.get("max_starts",2):
                return None
            busy=c.execute("SELECT count(*) FROM ecs_capacity WHERE cluster=? AND state!='stopped'",(self.cluster,)).fetchone()[0]
            if busy>=self.limit:
                return None
            token=hashlib.sha256(json.dumps([*key,generation]).encode()).hexdigest()
            request=dict(template,clientToken=token,startedBy=token[:32])
            c.execute("""INSERT INTO ecs_capacity(token,cluster,owner,run,step,generation,queued,created,state,request)
                         VALUES(?,?,?,?,?,?,?,?,'starting',?)""",(token,*key,generation,job.get("created_at",now),now,json.dumps(request)))
            return token

    def reconcile(self,ecs,now, *, allow_launch=True):
        with db(self.path,write=False) as c:
            tokens=[r[0] for r in c.execute("SELECT token FROM ecs_capacity WHERE cluster=? AND owner=? AND state!='stopped'",
                                            (self.cluster,self.owner))]
        for token in tokens:
            with db(self.path) as c:
                row=c.execute("""UPDATE ecs_capacity SET claimed_until=? WHERE token=? AND claimed_until<=? AND state!='stopped'
                                 RETURNING *""",(now+90,token,now)).fetchone()
            if not row:
                continue
            arn=row["arn"]
            if not arn:
                matches=ecs.list_tasks(cluster=self.cluster,startedBy=token[:32])["taskArns"]
                if len(matches)>1:
                    raise RuntimeError("Ambiguous task identity")
                if matches:
                    arn=matches[0]
                elif now-row["created"]<600:
                    if not allow_launch:
                        self.record(token, now, row["state"], None)
                        continue
                    # Identical request, including clientToken, after a lost reply.
                    result=ecs.run_task(**json.loads(row["request"]))
                    if not result.get("tasks"):
                        if result.get("failures"):
                            self.record(token,now,"stopped",None)
                            continue
                        raise RuntimeError("Unknown ECS response")
                    arn=result["tasks"][0]["taskArn"]
                else:
                    self.record(token,now,"unresolved",None)
                    continue
                self.record(token,now,"starting",arn,release=False)
            result=ecs.describe_tasks(cluster=self.cluster,tasks=[arn])
            tasks=result.get("tasks",[])
            if len(tasks)!=1 or tasks[0]["taskArn"]!=arn or tasks[0].get("startedBy")!=token[:32]:
                self.record(token,now,"unresolved",arn)
                continue
            task=tasks[0]
            status=task["lastStatus"]
            if status!="STOPPED" and now-row["created"]>self.config.get("max_task_seconds",1800):
                ecs.stop_task(cluster=self.cluster,task=arn,reason="Flywheel dispatch deadline")
            self.record(token,now,{"RUNNING":"running","STOPPED":"stopped"}.get(status,"starting"),arn,
                        started=task.get("startedAt"),stopped=task.get("stoppedAt"))

    def record(self,token,now,state,arn,release=True,started=None,stopped=None):
        def stamp(value):
            return int(value.timestamp()) if hasattr(value,"timestamp") else value
        with db(self.path) as c:
            c.execute("""UPDATE ecs_capacity SET arn=coalesce(arn,?),state=?,claimed_until=?,
                         launched=coalesce(launched,?),stopped=coalesce(stopped,?) WHERE token=? AND claimed_until=? AND state!='stopped'""",
                      (arn,state,0 if release else now+90,stamp(started) or (now if state=="running" else None),
                       (stamp(stopped) or now) if state=="stopped" else None,token,now+90))

    def recover_arn(self,ecs,token,arn):
        """Bind an operator-located task from ECS or retained task events after a lost acknowledgment."""
        result=ecs.describe_tasks(cluster=self.cluster,tasks=[arn])
        tasks=result.get("tasks",[])
        if len(tasks)!=1 or tasks[0]["taskArn"]!=arn or tasks[0].get("startedBy")!=token[:32]:
            raise ValueError("ECS did not verify the reservation identity")
        with db(self.path) as c:
            changed=c.execute("""UPDATE ecs_capacity SET arn=? WHERE owner=? AND cluster=? AND token=? AND state!='stopped'
                              AND (arn IS NULL OR arn=?)""",(arn,self.owner,self.cluster,token,arn)).rowcount
            if not changed:
                raise ValueError("Unknown reservation")

    def settle(self,entries):
        with db(self.path) as c:
            for e in entries:
                if (e["kind"] not in ("provider","infrastructure") or type(e["cents"])!=int or e["cents"]<0
                        or not isinstance(e["record"],str) or not e["record"]):
                    raise ValueError("Invalid usage line")
                if not c.execute("SELECT 1 FROM ecs_capacity WHERE cluster=? AND owner=? AND token=?",
                                 (self.cluster,self.owner,e["token"])).fetchone():
                    raise ValueError("Unknown owner reservation")
                args=(self.owner,e["kind"],e["record"],e["token"],e["cents"])
                c.execute("INSERT OR IGNORE INTO ecs_usage VALUES(?,?,?,?,?)",args)
                if not c.execute("SELECT 1 FROM ecs_usage WHERE owner=? AND kind=? AND record=? AND token=? AND cents=?",args).fetchone():
                    raise ValueError("Conflicting usage record")

    def metrics(self,now):
        with db(self.path,write=False) as c:
            key=(self.cluster,self.owner)
            rows=c.execute("SELECT * FROM ecs_capacity WHERE cluster=? AND owner=? ORDER BY created,token",key).fetchall()
            costs=dict(c.execute("""SELECT u.kind,sum(u.cents) FROM ecs_usage u JOIN ecs_capacity c ON c.token=u.token
                                    WHERE c.cluster=? AND c.owner=? GROUP BY u.kind""",key).fetchall())
            accepted=c.execute("""SELECT count(DISTINCT b.operation) FROM build_assignments b JOIN ecs_capacity c ON c.run=b.run_id
                WHERE c.cluster=? AND c.owner=? AND c.owner=b.owner AND json_extract(b.state,'$.outcome')='verified_draft_pr'""",key).fetchone()[0]
            total=sum(costs.values())
            busy=sum(max(0,(r["stopped"] or now)-r["created"]) for r in rows)
            start=min((r["created"] for r in rows),default=now)
            return dict(owner=self.owner,active=sum(r["state"]!="stopped" for r in rows),
                        queue_seconds=[max(0,r["created"]-r["queued"]) for r in rows],
                        cold_start_seconds=[max(0,r["launched"]-r["created"]) for r in rows if r["launched"] is not None],
                        owner_slot_utilization=busy/max(1,(now-start)*self.limit),
                        unresolved_age_seconds=[now-r["created"] for r in rows if r["state"]=="unresolved" or (r["state"]=="starting" and not r["arn"])],
                        cost_cents=costs,accepted_prs=accepted,reported_cents_per_accepted_pr=total/accepted if accepted else None)
