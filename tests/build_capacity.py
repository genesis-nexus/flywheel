"""Two dispatchers, one physical slot, a lost ECS response and delayed usage."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import os
import uuid
from unittest.mock import patch
import sys
import tempfile
import threading
import unittest

ROOT=Path(os.environ.get("FLYWHEEL_TEST_ROOT") or Path(__file__).resolve().parents[1])
sys.path.insert(0,str(ROOT/"infra/fargate"))
from capacity import Capacity
from dispatch import dispatch, plan
from intake.store import db as authority


class ECS:
    def __init__(self):
        self.tasks={}
        self.lock=threading.Lock()
        self.drop=True
        self.hidden=True

    def list_tasks(self,cluster,startedBy):
        return {"taskArns":[] if self.hidden else [t["taskArn"] for t in self.tasks.values() if t["startedBy"]==startedBy]}

    def run_task(self,**req):
        with self.lock:
            token=req["clientToken"]
            task=self.tasks.setdefault(token,dict(taskArn="arn/fixture/"+token,startedBy=req["startedBy"],lastStatus="PENDING"))
            if self.drop:
                self.drop=False
                raise TimeoutError("Fixture lost RunTask reply")
            return {"tasks":[task]}

    def describe_tasks(self,cluster,tasks):
        return {"tasks":[t for t in self.tasks.values() if t["taskArn"] in tasks]}

    def stop_task(self,cluster,task,reason):
        next(t for t in self.tasks.values() if t["taskArn"]==task)["lastStatus"]="STOPPED"


class PhysicalCapacity(unittest.TestCase):
    def setUp(self):
        dsn=os.environ.get("FLYWHEEL_TEST_PG_DSN")
        if dsn:
            from db import shared
            scope="capacity-"+str(uuid.uuid4())
            env=patch.dict(os.environ,FLYWHEEL_ORCHESTRATION_DSN=dsn,FLYWHEEL_ORCHESTRATION_SPACE=scope)
            env.start()
            self.addCleanup(env.stop)
            shared.initialize(None)
            def release():
                with shared.connection() as pg:
                    pg.execute(f"DELETE FROM {shared.TABLE} WHERE space=%s",(scope,))
            self.addCleanup(release)

    def test_hub_outage_still_enforces_task_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = dict(cluster="fixture", task_definition="pinned:1", owner="ada", physical_slots=2,
                          max_task_seconds=60, subnets=["private"], security_groups=["worker"])
            ledger = Capacity(Path(tmp)/"hub.sqlite", config)
            job = dict(id="running", cursor=0, attempt=1, owner="ada")
            token = ledger.reserve(job, next(plan([job], config, 100)), 100)
            ecs = ECS()
            ecs.drop = False
            ledger.reconcile(ecs, 100)
            ecs.tasks[token]["lastStatus"] = "RUNNING"
            waiting = dict(job, id="waiting")
            pending = ledger.reserve(waiting, next(plan([waiting], config, 150)), 150)

            with patch("dispatch.time.time", return_value=200), patch("dispatch.demand", side_effect=TimeoutError):
                with self.assertRaises(TimeoutError):
                    dispatch(config, ledger, ecs)
                self.assertEqual(ecs.tasks[token]["lastStatus"], "STOPPED")
                with self.assertRaises(TimeoutError):
                    dispatch(config, ledger, ecs)
            self.assertEqual(set(ecs.tasks), {token})
            with authority(ledger.path, write=False) as conn:
                states = dict(conn.execute("SELECT token,state FROM ecs_capacity"))
            self.assertEqual(states, {token:"stopped", pending:"starting"})

            with patch("dispatch.time.time", return_value=201), patch("dispatch.demand", return_value=[waiting]):
                dispatch(config, ledger, ecs)
            self.assertEqual(set(ecs.tasks), {token, pending})

    def test_race_and_delayed_settlement(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"hub.sqlite"
            config=dict(cluster="fixture",task_definition="pinned:1",physical_slots=1,owner="ada",
                        max_starts=2,max_task_seconds=180,subnets=["private"],security_groups=["worker"])
            with authority(path) as db:
                db.execute("CREATE TABLE build_assignments(operation,owner,run_id,state)")
                db.execute("INSERT INTO build_assignments VALUES(?,?,?,?)",("op","ada","job",json.dumps({"outcome":"verified_draft_pr"})))
            job=dict(id="job",cursor=0,attempt=1,owner="ada",created_at=90)
            other=dict(job,id="other",owner="bo")
            first,peer=Capacity(path,config),Capacity(path,config)
            foreign=Capacity(path,dict(config,owner="bo"))
            args=next(plan([job],config,100))
            def reserve(ledger):
                return ledger.reserve(job,args,100)
            with ThreadPoolExecutor(2) as pool:
                tokens=list(pool.map(reserve,[first,peer]))
            token=tokens[0]
            self.assertEqual(tokens,[token,token])
            self.assertIsNone(foreign.reserve(other,args,100))
            ecs=ECS()
            with self.assertRaises(TimeoutError):
                first.reconcile(ecs,100)
            peer.reconcile(ecs,110)
            self.assertEqual(len(ecs.tasks),1)
            self.assertEqual(first.metrics(115)["unresolved_age_seconds"],[15])
            ecs.tasks[token].update(lastStatus="STOPPED",startedAt=111,stoppedAt=118)
            peer.reconcile(ecs,195)
            self.assertEqual(first.metrics(195)["active"],0)
            second=peer.reserve(job,args,195)
            self.assertNotEqual(token,second)
            self.assertEqual(second,first.reserve(job,args,196))
            peer.reconcile(ecs,196)
            ecs.tasks[second].update(lastStatus="RUNNING",startedAt=199)
            first.reconcile(ecs,200)
            self.assertEqual(foreign.metrics(200)["cold_start_seconds"],[])
            first.reconcile(ecs,400)
            first.reconcile(ecs,401)
            self.assertEqual(len(ecs.tasks),2)
            self.assertIsNone(peer.reserve(job,args,402))
            foreign_token=foreign.reserve(other,args,403)
            self.assertTrue(foreign_token)
            ecs.drop=True
            with self.assertRaises(TimeoutError):
                foreign.reconcile(ecs,403)
            foreign.reconcile(ecs,1104)
            self.assertEqual(foreign.metrics(1104)["unresolved_age_seconds"],[701])
            self.assertEqual(len(ecs.tasks),3)
            with self.assertRaises(ValueError):
                foreign.recover_arn(ecs,foreign_token,ecs.tasks[token]["taskArn"])
            ecs.tasks[foreign_token]["lastStatus"]="STOPPED"
            foreign.recover_arn(ecs,foreign_token,ecs.tasks[foreign_token]["taskArn"])
            foreign.reconcile(ecs,1105)
            self.assertEqual(foreign.metrics(1105)["active"],0)
            entries=[dict(kind="provider",record="usage-1",token=token,cents=8),
                     dict(kind="infrastructure",record="aws-1",token=second,cents=3)]
            first.settle(entries)
            peer.settle(entries)
            with self.assertRaises(ValueError):
                peer.settle([dict(entries[0],cents=99)])
            with self.assertRaises(ValueError):
                foreign.settle(entries)
            metrics=first.metrics(405)
            self.assertEqual(metrics["reported_cents_per_accepted_pr"],11)
            self.assertEqual(metrics["cost_cents"],{"infrastructure":3,"provider":8})
            self.assertEqual(metrics["cold_start_seconds"],[11,4])
            self.assertEqual(metrics["active"],0)


if __name__=="__main__":
    unittest.main()
