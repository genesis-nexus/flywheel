"""Admission, review, corpus integrity and matched benchmark gates."""
import json
import hmac
import io
import hashlib
import uuid
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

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
        pins = [{"revision":"skill-review-v1", "delivery":"on_demand"}]
        sid=self.intake.create("dev",dict(self.spec, review_skills=pins),False)["id"]
        with db(self.db) as c:
            c.execute("""INSERT INTO resources VALUES
                ('changed','skill-review',2,'skill','New checklist','Changed after admission',0,'dev')""")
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
            self.assertEqual(profile["review_skills"][0]["revision"], "skill-review-v1")
            self.assertNotIn("Changed after admission", profile["review_skills"][0]["body"])
            self.assertEqual(profile["workflow_instruction"], "Mandatory review policy")
            self.assertEqual(evidence["head"],"d"*40)
            return {"findings":[{"file":"minutes.py","line":2,"regression":"Returns zero for nonzero input."}]}
        job=dict(run_id="run1",lease_id="lease1",attempt=1,instruction="Mandatory review policy")
        result=review_job(self.db,{"repository":"acme/repo"},job,reviewer)
        self.assertEqual(json.loads(result["body"])["head"],"d"*40)
        self.assertEqual(json.loads(result["body"])["review_skills"], pins)
        with self.assertRaises(CodingError):
            review_job(self.db,{"repository":"elsewhere/repo"},job,reviewer)
        with self.assertRaises(CodingError):
            review_job(self.db,{"repository":"acme/repo"},dict(job,lease_id="stale"),reviewer)

    def test_invalid_pins_rejected_before_fetch(self):
        good = {"revision":"skill-review-v1", "delivery":"always"}
        for pins in (None, [good, good], [good] * 9, [dict(good, delivery="sometimes")],
                     [dict(good, revision="absent")], [dict(good, revision="prompt-evidence-v1")]):
            with self.subTest(pins=pins), self.assertRaises(ValueError):
                self.intake.create("dev", dict(self.spec, review_skills=pins), True)
        self.assertFalse(self.reads)

    def test_prompt_and_read_only_skill_delivery(self):
        profile = dict(network="none", model="fixture", base_url="http://fixture",
                       hermes_image="fixture", workflow_instruction="Mandatory review policy")
        always = dict(revision="one", name="Policy", delivery="always", body="Always check the contract.")
        optional = dict(revision="two", name="Dates", delivery="on_demand", body="Check UTC rollover.")
        for skills in ([], [always], [always, optional]):
            def launch(command, *, stdin, **kwargs):
                prompt = json.load(stdin)
                self.assertEqual(prompt["workflow_instruction"], profile["workflow_instruction"])
                self.assertEqual(prompt["reviewer_feedback"], "Retry the dates")
                self.assertEqual(command[command.index("--max-turns")+1], "6" if optional in skills else "1")
                catalogue = prompt.get("skills", [])
                self.assertEqual(len(catalogue), len(skills))
                if always in skills:
                    self.assertEqual(catalogue[0]["instructions"], always["body"])
                self.assertNotIn(optional["body"], json.dumps(prompt))
                if optional in skills:
                    mount = command[command.index("--volume")+1]
                    host, guest, mode = mount.rsplit(":", 2)
                    self.assertEqual(mode, "ro")
                    file = Path(host) / Path(catalogue[1]["path"]).relative_to(guest)
                    self.assertEqual(list(Path(host).iterdir()), [file])
                    self.assertEqual(file.read_text(), optional["body"])
                else:
                    self.assertNotIn("--volume", command)
                process = MagicMock()
                process.__enter__.return_value = process
                process.stdout = io.BytesIO(b'{"findings":[]}')
                process.wait.return_value = 0
                return process

            with self.subTest(skills=skills), patch("runner.pr_review.subprocess.Popen", side_effect=launch), \
                    patch("runner.pr_review.subprocess.run"):
                result = infer(dict(profile, review_skills=skills), {"files":[]}, "Retry the dates")
                self.assertEqual(result, {"findings":[]})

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
