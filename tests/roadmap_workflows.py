"""Admission, review, corpus integrity and matched benchmark gates."""
import io
import json
import hmac
import hashlib
import uuid
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from benchmarks.workflows import CASES, prepare, score
from intake.providers import github
from intake.service import Intake
from intake.store import db
from runner.publisher import Publisher
from runner.sessions import initialize
from runner.pr_review import changed_lines, infer, report, review_job
from runner.hermes_coding import CodingError


class Reviews(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"hub.sqlite"
        self.template=json.loads((ROOT/"templates/hermes-pr-review.json").read_text())
        with db(self.db) as c:
            c.executescript((ROOT/"db/schema.sql").read_text())
            c.execute("INSERT INTO templates VALUES('hermes-pr-review',?)",(json.dumps(self.template),))
        users=[dict(id="dev",role="editor",central_token="test-central-runtime-token-0123456789"),dict(id="rev",role="reviewer")]
        self.intake=Intake(self.db,{"users":users},{"read":dict(provider="github",resources=["acme/repo"],
                          owners=["dev"],audience=["dev","rev"])},"","acme/repo")
        self.spec=dict(kind="pr_review",connection="read",reviewer="rev")
        self.pr=dict(number=19,node_id="PR_19",labels=[{"name":"flywheel-ready"}],draft=False,state="open",title="Minutes",
                     base={"sha":"b"*40},head={"sha":"c"*40},changed_files=1)
        self.file=dict(filename="minutes.py",additions=1,deletions=1,patch="@@ -2 +2 @@\n- return x\n+ return 0")
        self.reads=[]
        def collect(profile,spec):
            return list(github(profile,spec,"fixture",self.get))
        self.collect=patch("intake.service.collect",side_effect=collect)
        self.collect.start();self.addCleanup(self.collect.stop)
    def get(self,url,headers):
        self.reads.append(url)
        if "/files?" in url:return [self.file]
        if "/pulls?" in url:return [self.pr]
        return self.pr.copy()

    def test_new_head_is_admitted_once_with_immutable_evidence(self):
        sid=self.intake.create("dev",self.spec,False)["id"]
        self.assertFalse(self.intake.state("dev")["runs"])
        self.pr["head"]={"sha":"d"*40}
        self.intake.pull("dev",sid);self.intake.pull("dev",sid)
        receipts=self.intake.state("dev")["runs"]
        self.assertEqual(len(receipts),1)
        receipt=receipts[0]
        with db(self.db) as c:
            snap=dict(id="run1",template_id="hermes-pr-review",brief=receipt["brief"],status="running",
                      attempt=1,lease={"id":"lease1"},workflow=self.template)
            c.execute("INSERT INTO runs VALUES('run1','dev','rev','central','running',1,0,?)",(json.dumps(snap),))
        self.pr["head"]={"sha":"e"*40}
        def reviewer(profile,evidence,feedback):
            self.assertEqual(evidence["head"],"d"*40)
            return {"findings":[{"file":"minutes.py","line":2,"regression":"Returns zero for nonzero input."}]}
        job=dict(run_id="run1",lease_id="lease1",attempt=1)
        result=review_job(self.db,{"repository":"acme/repo"},job,reviewer)
        self.assertEqual(json.loads(result["body"])["head"],"d"*40)
        with self.assertRaises(CodingError):
            review_job(self.db,{"repository":"elsewhere/repo"},job,reviewer)
        with self.assertRaises(CodingError):
            review_job(self.db,{"repository":"acme/repo"},dict(job,lease_id="stale"),reviewer)

        profiles=[]
        def inspect(profile,evidence,feedback):
            profiles.append(profile)
            return {"findings":[]}
        job["instruction"]="Check error paths."
        review_job(self.db,{"repository":"acme/repo"},job,inspect)
        self.assertNotIn("review_rubric",profiles[-1])
        snap["workflow"]["steps"][0]["prompt"]="prompt-evidence-v1"
        with db(self.db) as c:
            c.execute("UPDATE runs SET snapshot=? WHERE id='run1'",(json.dumps(snap),))
        review_job(self.db,{"repository":"acme/repo"},job,inspect)
        self.assertEqual(profiles[-1]["review_rubric"],job["instruction"])

    def test_pinned_review_source_dispatch(self):
        for resource in ("skill-review-v1", "missing"):
            with self.assertRaisesRegex(ValueError,"correct kind"):
                self.intake.create("dev",dict(self.spec,resource_revision=resource),False)
        sid=self.intake.create("dev",dict(self.spec,resource_revision="prompt-evidence-v1"),False)["id"]
        self.pr["head"]={"sha":"d"*40}
        self.intake.pull("dev",sid)
        self.intake.users[0]["token"]="test"
        self.intake.hub="http://localhost"
        with patch("intake.service.urlopen") as post:
            self.intake.dispatch()
        sent=json.loads(post.call_args.args[0].data)
        self.assertEqual(sent["resource_revision"],"prompt-evidence-v1")
        self.assertEqual(sent["template_id"],"hermes-pr-review")

    def test_signed_synchronize_wakes_only_the_review_source(self):
        initialize(self.db)
        self.intake.create("dev",self.spec,False)
        self.pr["head"].update(repo={"full_name":"contributor/fork"},ref="feature")
        payload={"action":"synchronize","repository":{"full_name":"acme/repo"},"installation":{"id":3},"pull_request":self.pr}
        body=json.dumps(payload).encode();secret=b"fixture-key"
        headers={"X-GitHub-Event":"pull_request","X-GitHub-Delivery":str(uuid.uuid4()),
                 "X-Hub-Signature-256":"sha256="+hmac.new(secret,body,hashlib.sha256).hexdigest()}
        publisher=Publisher(self.db,{},dict(repository="acme/repo",installation_id=3))
        with self.assertRaises(PermissionError):publisher.webhook(headers,body+b" ",secret,self.intake.wake_issues)
        for _ in range(2):
            self.assertTrue(publisher.webhook(headers,body,secret,self.intake.wake_issues)["accepted"])
        with db(self.db) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM intake_issue_wakes").fetchone()[0],1)
            self.assertEqual(c.execute("SELECT count(*) FROM intake_issue_deliveries").fetchone()[0],1)

    def test_binary_and_partial_diffs_never_get_a_clean_verdict(self):
        self.file.pop("patch")
        self.intake.create("dev",self.spec,False)
        record=self.intake.state("dev")["items"][0]
        self.assertFalse(record["evidence"]["complete"])
        self.file.update(patch="@@ -1 +1 @@\n- x\n+ y",additions=50)
        rows=list(github({},dict(kind="pulls",selector="acme/repo",ready="flywheel-ready"),"k",self.get))
        self.assertFalse(rows[0]["valid"])
        self.assertEqual(rows[0]["evidence"]["files"],[])

    def test_a_large_text_diff_is_collected_and_a_huge_one_is_not(self):
        def collected(files,size):
            patch_="@@ -0,0 +1 @@\n+"+"x"*size
            rows=[dict(filename=f"f{i}.py",additions=1,deletions=0,patch=patch_) for i in range(files)]
            self.pr["changed_files"]=files
            get=lambda url,headers:rows if "/files?" in url else self.get(url,headers)
            return list(github({},dict(kind="pulls",selector="acme/repo",ready="flywheel-ready"),"k",get))[0]["evidence"]
        self.assertEqual(len(collected(60,1000)["files"]),60)
        self.assertTrue(collected(2,60000)["complete"])
        self.assertFalse(collected(2,120000)["complete"])
        self.assertFalse(collected(101,10)["complete"])

    def test_the_review_waits_for_its_own_limit(self):
        waited=[]
        class Agent:
            def __init__(self,*a,**k):self.stdout=io.BytesIO(b'{"findings":[]}')
            def __enter__(self):return self
            def __exit__(self,*a):pass
            def wait(self,timeout):waited.append(timeout);return 0
        profile=dict(network="n",hermes_image="i",model="m",base_url="http://127.0.0.1")
        with patch("runner.pr_review.subprocess.Popen",Agent),patch("runner.pr_review.subprocess.run"):
            for extra in ({},dict(review_seconds=700)):
                infer(dict(profile,**extra),dict(files=[self.file]),"")
        self.assertEqual(waited,[300,700])

    def test_review_response_rejects_unanchored_findings(self):
        evidence={"repository":"acme/repo","number":19,"base":"a","head":"b","files":[self.file]}
        self.assertEqual(changed_lines(evidence["files"]),{("minutes.py",2)})
        for response in ({}, {"findings":[{"file":"minutes.py","line":1,"regression":"Unrelated"}]}):
            with self.assertRaises(CodingError):report(evidence,response)
        self.assertEqual(report(evidence,{"findings":[]})["findings"],[])
        removed={"file":"minutes.py","line":2,"side":"base","regression":"Removed the computed return value."}
        self.assertEqual(report(evidence,{"findings":[removed]})["findings"],[removed])


class Corpus(unittest.TestCase):
    def test_all_ticket_and_review_controls_against_independent_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"cases";manifest=prepare(path);repo=path/"repository"
            for case,pr,ticket in zip(CASES,manifest["reviews"],manifest["tickets"]):
                def check_at(revision):
                    subprocess.run(["git","-C",str(repo),"checkout","-q","--detach",revision],check=True)
                    return subprocess.run([sys.executable,str(ROOT/"benchmarks/check_ticket.py"),ticket["id"]],cwd=repo,
                                          capture_output=True).returncode
                self.assertNotEqual(check_at(manifest["revision"]),0)
                self.assertEqual(check_at(pr["base"]),0)
                self.assertEqual(check_at(pr["head"])!=0,pr["defective"])
            coding=[dict(ticket=t["id"],system=s,revision=manifest["revision"],model="fixture",
                         receipt=s+t["id"],reviewer="judge",accepted=True,cost=1,seconds=4,interventions=0,budget=2)
                    for t in manifest["tickets"] for s in ("flywheel","openhands")]
            reviews=[dict(id=r["id"],head=r["head"],reviewer="judge",receipt=r["id"],
                          true_finding=r["defective"],raised_finding=r["defective"]) for r in manifest["reviews"]]
            self.assertTrue(score(manifest,dict(coding=coding,reviews=reviews))["passed"])
            coding[0]["model"]="other"
            with self.assertRaises(ValueError):score(manifest,dict(coding=coding,reviews=reviews))

if __name__=="__main__":unittest.main()
