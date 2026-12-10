"""Offline pilot through the paired intake gateways and actual Rust hub; Linux Docker required."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/"apps/flywheel/src/repository_build"),str(ROOT/"tests/fixtures/repository-builds")]
from intake.service import Intake
from intake.gateway import gateway
from intake.providers import jira
from smoke import api, port, wait
from fixture import HostedGit, create_repository, jira_pages, jira_profile
from worker import Worker, Hub, Supervisor
from publisher import Service
from isolation import DOCKER
from build_backend import DOCKER_SKIP, IMAGE

class Pilot(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        users=[dict(id=id,role=role,token=secrets.token_hex(20),budget_cents=75) for id,role in
               [("owner-ada","editor"),("reviewer-lee","reviewer"),("member-bo","viewer")]]
        users[0]["central_token"]=secrets.token_hex(20)
        self.owner,self.reviewer,self.member=[u["token"] for u in users]
        self.worker=users[0]["central_token"]
        config=dict(users=users,adapters={"demo":{"type":"demo"}})
        cfg=root/"users.json";cfg.write_text(json.dumps(config))
        self.fixture=create_repository(root/"mirror")
        fixture_root=ROOT/"tests/fixtures/repository-builds"
        criterion=dict(profile="calendar-v1",assertion="Weekend days are excluded",test_inputs_digest=self.fixture["test_inputs_digest"])
        self.cfg=dict(enabled=True,connection="fixture-jira",principal="owner-ada",repository="fixture/calendar",target="central",
                      base_ref="refs/heads/main",base_sha=self.fixture["base_sha"],criteria=[criterion],image="sha256:"+"1"*64,
                      budget_cents=75,publication_audience="private_repository",mirror=str(root/"mirror"),private_dir=str(root/"private"),
                      database=str(root/"exec.sqlite"),candidate_dir=str(root/"packs"),publisher_db=str(root/"delivery.sqlite"),
                      object_store=str(root/"mirror"),timeout_seconds=30,argv=["git","apply","/work/dependencies"],
                      dependency={"path":str(fixture_root/"known-fix.patch"),"digest":"sha256:"+__import__("hashlib").sha256((fixture_root/"known-fix.patch").read_bytes()).hexdigest()},
                      profiles={"calendar-v1":dict(argv=["python3","-B","test_weekend.py"],patch=str(fixture_root/"regression.patch"),
                          digest=criterion["test_inputs_digest"],assertion=criterion["assertion"],failure_exit=1,
                          failure_line="AssertionError: 2 != 1 : Weekend days are excluded",pass_line="OK")})
        self.profile=root/"profile.json";self.profile.write_text(json.dumps(self.cfg))
        db=root/"hub.sqlite"
        backend=port()
        self.hub="http://127.0.0.1:"+str(backend)
        binary=os.environ.get("FLYWHEEL_TEST_BINARY",str(ROOT/"target/debug/flywheel"))
        env=dict(os.environ,FLYWHEEL_BUILD_PROFILE=str(self.profile),FLYWHEEL_DB=str(db),FLYWHEEL_CONFIG=str(cfg),FLYWHEEL_BIND="127.0.0.1:"+str(backend))
        self.proc=subprocess.Popen([binary,"hub"],env=env,stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop,self.proc)
        wait(lambda:api(self.hub,"/api/state",self.owner))
        local=port()
        peer=subprocess.Popen([binary,"local"],env=dict(env,FLYWHEEL_CENTRAL_URL=self.hub,FLYWHEEL_BIND="127.0.0.1:"+str(local)),stderr=subprocess.DEVNULL)
        self.addCleanup(self.stop,peer)
        source=jira_profile()
        jira_cfg=dict(source["connection"],provider="jira",owners=["owner-ada"],audience=["owner-ada","reviewer-lee"])
        self.intake=Intake(db,config,{"fixture-jira":jira_cfg},self.hub)
        self.urls=[]
        for target in [backend,local]:
            g=gateway(0,target,self.intake);self.addCleanup(g.server_close);self.addCleanup(g.shutdown)
            self.urls.append("http://127.0.0.1:"+str(g.server_port))
        self.spec=dict(source["selection"],kind="jira",template="repository-build",repository="fixture/calendar",reviewer="reviewer-lee",target="central",connection="fixture-jira",on_change=True)
        self.remote=HostedGit(self.fixture["base_sha"],drop_once=("branch_push","draft_pr"))
        self.link=Hub(self.hub,self.worker)

    @staticmethod
    def stop(proc):
        proc.terminate();proc.wait(timeout=10)

    def admit(self,second=False):
        records=list(jira_pages())
        def collect(config,spec):
            return list(jira(config,spec,"fixture",lambda *args:records[0]))
        def action(name,body=None):
            return api(self.urls[0],"/api/intake/"+name,self.owner,body)
        with patch("intake.service.collect",collect):
            src=action("create",self.spec)["id"]
            action("pull",{"source":src}); action("pull",{"source":src})
            item=action("state")["items"][0]
            action("accept",dict(source=src,id=item["id"],brief=item["brief"],revision=item["revision"]))
            if second:
                records[0]["issues"][0]["key"]="CAL-8"
                records[0]["issues"][0]["id"]="10008"
                action("pull",{"source":src})
                item=next(i for i in action("state")["items"] if i["state"]=="review")
                action("accept",dict(source=src,id=item["id"],brief=item["brief"],revision=item["revision"]))
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda _:self.intake.dispatch(),range(2)))
        jobs=self.link.jobs()
        self.assertEqual(len(jobs),1,action("state")["runs"])
        return jobs[0]["submit"]["identity"]["operation_id"]

    def test_scope_budget_and_cancel(self):
        op=self.admit(second=True)
        for base in self.urls:
            self.assertEqual(api(base,"/api/builds",self.member),[])
            for suffix in ("","/events","/artifact"):
                api(base,"/api/builds/"+op+suffix,self.member,status=404)
        api(self.urls[1],"/api/builds/"+op+"/cancel",self.owner,{})
        self.assertTrue(self.link.jobs()[0]["state"]["cancellation"])

    @unittest.skipIf(DOCKER_SKIP,DOCKER_SKIP)
    def test_end_to_end(self):
        subprocess.run(DOCKER+["pull",IMAGE],check=True,stdout=subprocess.DEVNULL)
        self.cfg["image"]=subprocess.check_output(DOCKER+["image","inspect","--format","{{.Id}}",IMAGE],text=True).strip()
        self.profile.write_text(json.dumps(self.cfg))
        op=self.admit()
        service=Service(self.link,self.cfg,self.remote)
        class LostAcceptance(Supervisor):
            dropped=False
            def exchange(self,msg):
                frames=super().exchange(msg)
                if msg["kind"]=="submit" and not LostAcceptance.dropped:
                    LostAcceptance.dropped=True
                    raise TimeoutError("Fixture lost acceptance")
                return frames
        worker=Worker(self.cfg,self.link,service.dispatch,LostAcceptance)
        with self.assertRaises(TimeoutError):
            worker.tick(self.link.jobs()[0])
        for _ in range(32):
            worker.tick(self.link.jobs()[0])
            if self.link.jobs()[0]["decision"]=="pending":
                break
        job=self.link.jobs()[0]
        self.assertEqual(job["decision"],"pending",job)
        head=job["state"]["head_sha"]
        for base in self.urls:
            self.assertEqual(api(base,"/api/intake/board",self.owner)[0]["build"]["head_sha"],head)
            reviewer=api(base,"/api/intake/board",self.reviewer)[0]["build"]
            self.assertNotIn("source_id",reviewer)
            self.assertEqual(api(base,"/api/intake/board",self.member),[])
            self.assertEqual(api(base,"/api/outcomes?kind=pr",self.owner)["items"][0]["build"]["head_sha"],head)
        self.assertEqual((self.remote.pushes,len(self.remote.pulls)),(1,1))
        api(self.urls[1],"/api/builds/"+op+"/decision",self.reviewer,dict(head_sha=head,decision="approved"))
        worker.tick(self.link.jobs()[0])
        self.assertEqual(api(self.hub,"/api/builds/"+op,self.owner)["lane"],"Done")
        trace=api(self.hub,"/api/builds/"+op+"/events",self.owner)
        output=os.environ.get("FLYWHEEL_TEST_TRACE")
        if output:
            Path(output).write_text(json.dumps({"fixture":True,"events":trace,"pull":self.remote.pulls[0]},indent=2))
        self.remote.inject_conflicting_head("refs/heads/flywheel/"+op,"c"*40)
        worker.tick(self.link.jobs()[0])
        self.assertEqual(api(self.hub,"/api/builds/"+op,self.owner)["status"],"validation_required")
        api(self.hub,"/api/builds/"+op+"/decision",self.reviewer,dict(head_sha=head,decision="approved"),404)

if __name__=="__main__":
    unittest.main()
