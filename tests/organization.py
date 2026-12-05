"""Corporate reference acceptance with real JWT signatures, SQLite, Git and the publisher fixture."""
import copy
import json
import os
from pathlib import Path
import sqlite3
import signal
import subprocess
import sys
import time
import tempfile
import unittest
import uuid
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from unittest.mock import patch
import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
import coding_phase2
from smoke import port,wait
from enterprise import policy
from enterprise.bootstrap import validate_connections
from enterprise.console import Organization
from enterprise.identity import Identity
from intake.gateway import gateway
from intake.providers import item
from intake.service import Intake
from intake.store import db
from runner import sessions
from runner.hermes_coding import CodingJobs


class Corporate(unittest.TestCase):
    def setUp(self):
        self.fixture=coding_phase2.PhaseTwo()
        self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        f=self.fixture; self.path=f.path;self.repo=f.repo
        self.work=dict(repository=self.repo,model="approved-model",network="model-gateway",check="/opt/checks/acceptance",container_engine="podman")
        self.work.update(base_url="https://model.example.invalid/v1",
                         hermes_image="registry.example.invalid/hermes@sha256:"+"a"*64,
                         verifier_image="registry.example.invalid/checks@sha256:"+"b"*64)
        self.users=[dict(id=name,role=role,token="private-service-token-"+name) for name,role in
                    [("developer","editor"),("reviewer","reviewer"),("compliance","reviewer"),("operator","admin")]]
        self.users[0]["central_token"] = "test-central-runtime-token-0123456789"
        self.profiles={"Jira":dict(provider="jira",owners=["developer"],audience=["developer","reviewer","operator"],
                                   projects=["APP"],site="https://example.invalid",token_env="READ_JIRA")}
        self.intake=Intake(self.path,dict(users=self.users),self.profiles,"",self.repo)
        self.template=json.loads((ROOT/"templates/hermes-coding.json").read_text())
        with db(self.path) as c:c.execute("INSERT INTO templates VALUES('hermes-coding',?)",(json.dumps(self.template),))
        policy.initialize(self.path)
        def doc(name):
            data=json.loads((ROOT/f"examples/organization/{name}.json").read_text())
            data["repositories"][self.repo]=data["repositories"].pop("example/service")
            return data
        self.standard,self.restricted=doc("standard"),doc("restricted")
        self.v1=policy.activate(self.path,self.standard,self.work,"operator")
        self.console=Organization(self.path,self.work)
        self.key=Ed25519PrivateKey.generate()
        jwk=json.loads(jwt.algorithms.OKPAlgorithm.to_jwk(self.key.public_key()))
        jwk.update(kid="reference",use="sig")
        conf=dict(issuer="https://id.example.invalid",audience="flywheel-api",origins=["https://flywheel.example.invalid"],
                  algorithm="EdDSA",keys=[jwk],subjects={"subject-"+u["id"]:u["id"] for u in self.users},
                  groups={u["id"]:u["role"] for u in self.users})
        fn=f.dir/"id.json";fn.write_text(json.dumps(conf))
        self.identity=Identity(fn,self.users)
        self.server=gateway(0,1,self.intake,None,self.identity,self.console)
        self.addCleanup(self.server.server_close);self.addCleanup(self.server.shutdown)
        self.origin=f"http://127.0.0.1:{self.server.server_port}"
    def token(self,who,**claims):
        now=int(time.time())
        payload=dict(iss="https://id.example.invalid",aud="flywheel-api",sub="subject-"+who,groups=[who],exp=now+60,iat=now)
        return jwt.encode(dict(payload,**claims),self.key,algorithm="EdDSA",headers={"kid":"reference"})
    def api(self,who,path,body=None,token=None):
        request=Request(self.origin+"/api/org/"+path,data=json.dumps(body).encode() if body is not None else None,
                        headers={"Content-Type":"application/json","Authorization":"Bearer "+(token or self.token(who))})
        with urlopen(request,timeout=3) as result:return json.load(result)
    def start(self,brief="Reference task"):
        f=self.fixture;f.rid=str(uuid.uuid4());f.lease=str(uuid.uuid4())
        f.run=dict(id=f.rid,owner="developer",reviewer="reviewer",attempt=1,status="running",artifacts=[],brief=brief,
                   workflow=self.template,template_id="hermes-coding",lease={"id":f.lease,"expires_at":int(time.time())+120})
        f.write()
        f.worker=sessions.WorkerSession.for_job(self.path,dict(run_id=f.rid,lease_id=f.lease,attempt=1),"main",self.repo)
        return f.rid

    def test_opt_in_tests_only_policy_publishes_once(self):
        from enterprise.autopublish import tick
        f=self.fixture
        bot={"id":"release-bot","role":"reviewer","token":"private-service-only"}
        doc=copy.deepcopy(self.standard);doc["defaults"]["approvals"]=0
        doc["defaults"]["reviewers"].append(bot["id"])
        with self.assertRaises(ValueError):policy.activate(self.path,doc,self.work,"operator")
        with db(self.path) as c:c.execute("INSERT INTO organization_automation VALUES(1,?)",(bot["id"],))
        policy.activate(self.path,doc,self.work,"operator")
        with self.assertRaises(sqlite3.IntegrityError):self.start()
        # Construct a hub review with the same evidence as the publisher integration fixture.
        rid=str(uuid.uuid4());f.rid=rid;f.lease=str(uuid.uuid4())
        f.run=dict(id=rid,owner="developer",reviewer=bot["id"],attempt=1,cursor=1,status="running",artifacts=[],
                   brief="Tests-only ticket",workflow=self.template,template_id="hermes-coding",
                   lease={"id":f.lease,"expires_at":int(time.time())+120})
        def save():
            with db(self.path) as c:
                c.execute("""INSERT INTO runs VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                          status=excluded.status,snapshot=excluded.snapshot""",
                          (rid,"developer",bot["id"],"central",f.run["status"],1,0,json.dumps(f.run)))
        f.write=save;save();f.worker=sessions.WorkerSession.for_job(self.path,dict(run_id=rid,lease_id=f.lease,attempt=1),"main",self.repo)
        f.prepare()
        with db(self.path) as c:c.execute("DELETE FROM coding_signoffs WHERE run=?",(rid,))
        f.run["status"]="review";save()
        calls=[]
        def decision(hub,principal,run,attempt,cursor):
            calls.append(run);f.run["status"]="completed";save()
            artifact=f.run["artifacts"][-1]["artifact"]
            with db(self.path) as c:c.execute("INSERT INTO coding_signoffs VALUES(?,?,?,?,?)",(rid,1,0,artifact["verification_id"],principal["id"]))
        for _ in range(2):tick(self.path,"",bot,f.publisher,decision)
        self.assertEqual(calls,[rid]);self.assertEqual(f.remote.pr_writes,1)

    def test_standard_profile_publishes_after_assigned_approval(self):
        f=self.fixture;rid=self.start();f.prepare()
        self.assertEqual(self.api("compliance","pending"),[])
        self.assertEqual(f.publish()["number"],5)
        events=self.api("operator","audit",{})["events"]
        self.assertTrue(any(e["run"]==rid and e["action"]=="approve" and e["actor"]=="reviewer" for e in events))

    def test_reference_policies_and_rollback_on_one_installation(self):
        f=self.fixture
        old=self.start()
        v2=self.api("operator","activate",dict(document=self.restricted,expected=self.v1))["active"]
        with self.assertRaises(sqlite3.IntegrityError):self.start()
        with patch("intake.service.collect",return_value=[]):
            sid=self.intake.create("developer",dict(kind="jira",connection="Jira",template="hermes-coding",family="jira",
                reviewer="reviewer",target="central",repository=self.repo,selector="project=APP",ready="Ready",automatic=True),False)["id"]
        row=item("jira:1","Shipping","Correct the threshold",True,"https://example.invalid/APP-1","v1")
        with patch("intake.service.collect",return_value=[row]):self.intake.pull("developer",sid)
        brief=self.intake.state("developer")["runs"][0]["brief"]
        rid=self.start(brief);f.prepare()
        with self.assertRaises(PermissionError):f.publish()
        self.assertEqual(f.remote.pr_writes,0)
        pending=self.api("compliance","pending")
        self.assertEqual([r["run"] for r in pending],[rid])
        detail=self.api("compliance","review/"+rid); expectation={k:detail[k] for k in ("evidence","attempt")}
        with self.assertRaises(HTTPError):self.api("reviewer","review/"+rid,expectation)
        self.assertTrue(self.api("compliance","review/"+rid,expectation)["endorsed"])
        candidate=json.dumps(detail["candidate"])
        with db(self.path) as c:c.execute("UPDATE coding_attempts SET candidate=json_set(candidate,'$.output','altered') WHERE run=?",(rid,))
        with self.assertRaises((ValueError,PermissionError)):f.publish()
        with db(self.path) as c:c.execute("UPDATE coding_attempts SET candidate=? WHERE run=?",(candidate,rid))
        self.assertEqual(f.publish()["number"],5)
        self.assertEqual(self.api("operator","rollback",dict(version=self.v1,expected=v2))["active"],self.v1)
        with db(self.path,write=False) as c:
            self.assertEqual(policy.bound(c,old)["version"],self.v1)
            self.assertEqual(policy.bound(c,rid)["version"],v2)
        actions=[e["action"] for e in self.api("operator","audit",{})["events"]]
        self.assertIn("endorse",actions);self.assertIn("publish",actions)
        self.assertEqual(actions.count("activate"),3)

    def test_scope_identity_and_connector_revocation(self):
        for token in ("private-service-token-operator",self.token("operator",aud="other"),self.token("operator",exp=1),
                      self.token("operator",groups=["developer"])):
            with self.assertRaises(HTTPError) as error:self.api("operator","profiles",token=token)
            self.assertEqual(error.exception.code,403)
        with self.assertRaises(HTTPError) as error:self.api("developer","audit",{})
        self.assertEqual(error.exception.code,403)
        with self.assertRaises(PermissionError):
            self.identity.internal_bearer({"X-Forwarded-Access-Token":self.token("operator"),"Origin":"https://other.invalid"},"POST")
        validate_connections(self.profiles,self.users,{"MODEL_SECRET"})
        with self.assertRaises(ValueError):validate_connections(self.profiles,self.users,{"READ_JIRA"})
        rid=self.start()
        policy.authorize_worker(self.path,rid,self.work)
        with self.assertRaises(PermissionError):policy.authorize_worker(self.path,rid,dict(self.work,model="unapproved"))
        with self.assertRaises(PermissionError):policy.authorize_worker(self.path,self.fixture.run["id"],dict(self.work,repository="other/repo"))

    @unittest.skipIf(os.name=="nt","uses executable fixtures and POSIX process groups")
    def test_private_launcher_entrypoint_and_identity_translation(self):
        f=self.fixture; f.prepare()
        files=f.dir/"deployment"; files.mkdir()
        def write(name,data):
            path=files/name;path.write_text(json.dumps(data));return str(path)
        deploy=write("deploy.json",dict(state_dir="state",identity=str(f.dir/"id.json"),policy="standard.json",
                     users=[dict(id=u["id"],role=u["role"],budget_cents=300) for u in self.users]))
        write("standard.json",self.standard)
        coding=write("coding.json",dict(self.work,checkout=str(f.dir/"repo"),revision=f.remote.base))
        (files/"test.pem").touch()
        pub=write("publisher.json",dict(app_id=1,installation_id=2,base_branch="main",private_key="test.pem",webhook_secret_env="TEST_SIGNING_SECRET"))
        engine=files/"podman";engine.write_text("#!/bin/sh\nexit 0\n");engine.chmod(0o755)
        binary=ROOT/"target/debug/flywheel"
        if not binary.exists():
            binary=files/"fixture-hub"
            binary.write_text("#!"+sys.executable+"\n"+"""import os,json
from http.server import BaseHTTPRequestHandler,HTTPServer
import sys,time
if sys.argv[1]=="runtime":
    while True: time.sleep(60)
class Hub(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        response={}
        if self.path=="/api/state":
            users=json.load(open(os.environ["FLYWHEEL_CONFIG"]))["users"]
            user=next(u for u in users if self.headers["Authorization"]=="Bearer "+u["token"])
            response={"user":{"id":user["id"],"role":user["role"]}}
        self.send_response(200);self.end_headers();self.wfile.write(json.dumps(response).encode())
host,port=os.environ["FLYWHEEL_BIND"].split(":")
HTTPServer((host,int(port)),Hub).serve_forever()
""");binary.chmod(0o755)
        ports=set()
        while len(ports)<3:ports.add(port())
        http,local,adapter=ports
        options=[sys.executable,str(ROOT/"scripts/dev.py"),"--corporate",deploy,"--hermes-coding",coding,"--github-publisher",pub,
                 "--bin",str(binary),"--hub-port",str(http),"--local-port",str(local),"--adapter-port",str(adapter)]
        env=dict(os.environ,PATH=str(files)+os.pathsep+os.environ["PATH"],TEST_SIGNING_SECRET="fixture-only-signing-key-0123456789")
        with tempfile.TemporaryFile() as logs:
            proc=subprocess.Popen(options,env=env,stdout=logs,stderr=logs,start_new_session=True)
            try:
                origin=f"http://127.0.0.1:{http}"
                def state():
                    if proc.poll() is not None:raise AssertionError("Corporate launcher exited before readiness")
                    with urlopen(Request(origin+"/api/state",headers={"Authorization":"Bearer "+self.token("operator")}),timeout=2) as res:
                        return json.load(res)
                self.assertEqual(wait(state)["user"]["id"],"operator")
                with urlopen(Request(origin+"/api/extensions",headers={"Authorization":"Bearer "+self.token("operator")})) as res:
                    self.assertEqual(json.load(res),[])
                with urlopen(Request(origin+"/api/org/profiles",headers={"X-Forwarded-Access-Token":self.token("operator")})) as res:
                    self.assertTrue(json.load(res)["active"])
                with self.assertRaises(HTTPError) as blocked:urlopen(origin+"/api/state")
                self.assertEqual(blocked.exception.code,403)
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                    try:proc.wait(timeout=7)
                    except subprocess.TimeoutExpired:os.killpg(proc.pid,signal.SIGKILL);proc.wait()
            logs.seek(0);self.assertNotIn(b"#token=",logs.read())

    def test_reject_weak_overrides_and_stale_activation(self):
        for bad in (dict(approvals=0),dict(models=["other"]),dict(budget_cents=300),dict(retention_days=180),dict(extra="bad")):
            doc=copy.deepcopy(self.standard);doc["repositories"][self.repo]=bad
            with self.assertRaises(ValueError):policy.activate(self.path,doc,self.work,"operator")
        with self.assertRaises(ValueError):policy.activate(self.path,self.restricted,self.work,"operator",expected="stale")

    def test_retention_preview_preserves_live_evidence(self):
        f=self.fixture;rid=self.start();f.prepare();f.publish()
        receipts=f.dir/"receipts.sqlite";CodingJobs(receipts)
        future=int(time.time())+91*86400
        self.assertEqual(policy.retention(self.path,now=future,job_store=receipts)["runs"],1)
        with db(self.path) as c:self.assertIsNotNone(c.execute("SELECT candidate FROM coding_attempts WHERE run=?",(rid,)).fetchone())
        policy.retention(self.path,True,now=future,job_store=receipts)
        with db(self.path) as c:
            self.assertEqual(json.loads(c.execute("SELECT snapshot FROM runs WHERE id=?",(rid,)).fetchone()[0])["artifacts"],[])
            self.assertEqual(c.execute("SELECT number FROM coding_publications WHERE run=?",(rid,)).fetchone()[0],5)
            self.assertEqual(policy.bound(c,rid)["version"],self.v1)
        self.assertEqual(policy.retention(self.path,now=future,job_store=receipts)["runs"],0)

if __name__=="__main__":unittest.main()
