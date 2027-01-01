"""Exercise signed issue intake, durable dispatch, reviewer visibility and draft publication."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from coding_phase2 import GitHubFixture
from intake.gateway import gateway
from intake.providers import collect
from intake.service import Intake
from intake.store import db, issue_for_run
from runner.console_service import CodingConsole
from runner import sessions
from runner.publisher import Publisher, branch_slug, publication_branch, publication_branches
from smoke import api, port, wait
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BINARY = ROOT / "target/debug" / ("flywheel.exe" if os.name == "nt" else "flywheel")
REPO = "acme/example"


class IssueWorkflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "hub.sqlite"
        self.users = [{"id":name, "role":role, "token":"testing-"+name+"-token-0123456789", "budget_cents":100}
                      for name,role in [("developer","editor"),("reviewer","reviewer"),("other","viewer")]]
        self.users[0]["central_token"] = "test-central-runtime-token-0123456789"
        self.connection = {"provider":"github","owners":["developer"],"audience":["developer","reviewer"],
                           "resources":[REPO],"token_env":"ISSUE_TEST_TOKEN"}
        self.template = json.loads((ROOT/"templates/hermes-coding.json").read_text())
        with db(self.path) as c:
            c.executescript((ROOT/"db/schema.sql").read_text())
            c.execute("INSERT INTO templates VALUES(?,?)", ("hermes-coding", json.dumps(self.template)))
        self.console = CodingConsole(self.path)
        self.console.secret = b"fixture-webhook-secret-for-issues"
        self.console.publisher = Publisher(self.path, {}, {"installation_id":123, "repository":REPO,"base_branch":"main"})
        self.issue = {"node_id":"I_42","number":42,"state":"open","labels":[],"title":"Update value",
                      "body":"Set value to new. The independent check must pass.\n\n## Files in scope\n\n- value\n","updated_at":"v1",
                      "html_url":f"https://github.com/{REPO}/issues/42"}
        self.intake = self.new_intake()
        token = patch.dict(os.environ, ISSUE_TEST_TOKEN="fixture"); token.start(); self.addCleanup(token.stop)
        provider = patch("intake.service.collect", side_effect=lambda c,s:collect(c,s,get=self.read_provider))
        provider.start(); self.addCleanup(provider.stop)
        self.secret = self.console.secret
        self.source = self.intake.create("developer", dict(kind="issue_to_pr",connection="issues",reviewer="reviewer"),False)["id"]
        self.server = gateway(0,1,self.intake,self.console)
        self.addCleanup(self.server.server_close); self.addCleanup(self.server.shutdown)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"

    def new_intake(self, repo=REPO):
        return Intake(self.path, {"users":self.users}, {"issues":self.connection}, "", repo)

    def read_provider(self,url,headers):
        self.assertEqual(headers["Authorization"],"Bearer fixture")
        self.assertTrue(url.startswith("https://api.github.com/repos/"+REPO))
        return [self.issue, dict(self.issue, pull_request={})] if "?" in url else {"id":9}

    def deliver(self, key=None, *, repo=REPO, installation=123, label="flywheel-ready", secret=None):
        payload = dict(action="labeled",repository={"full_name":repo},
                       label={"name":label},issue={"labels":[{"name":label}],"body":"Untrusted webhook brief"})
        if installation is not None:
            payload["installation"] = {"id":installation}
        body = json.dumps(payload).encode()
        headers = {"X-GitHub-Event":"issues","X-GitHub-Delivery":key or str(uuid.uuid4()),
                   "X-Hub-Signature-256":"sha256="+hmac.new(secret or self.secret,body,hashlib.sha256).hexdigest()}
        with urlopen(Request(self.origin+"/webhooks/github",body,headers=headers), timeout=5) as response:
            return json.load(response)["accepted"]

    def counts(self):
        with db(self.path,write=False) as c:
            return tuple(c.execute("SELECT count(*) FROM "+table).fetchone()[0] for table in
                         ("intake_issue_deliveries","intake_issue_wakes","intake_dispatch"))

    def mark_ready(self):
        self.issue.update(labels=[{"name":"flywheel-ready"}],updated_at="v2")

    def test_untrusted_delivery_cannot_queue(self):
        with self.assertRaises(HTTPError) as error:
            self.deliver(secret=b"wrong")
        self.assertEqual(error.exception.code,403)
        self.assertFalse(self.deliver(repo="other/repo"))
        self.assertFalse(self.deliver(installation=456))
        self.assertFalse(self.deliver(label="some-label"))
        self.intake.action("developer","toggle",{"source":self.source})
        self.assertFalse(self.deliver())
        self.assertEqual(self.counts(),(0,0,0))

    def test_pat_publisher_receives_signed_repository_webhook(self):
        self.console.publisher.cfg = {"auth_method":"pat", "repository":REPO, "base_branch":"main"}
        self.assertFalse(self.deliver(installation=123))
        self.assertFalse(self.deliver(repo="other/repo", installation=None))
        with self.assertRaises(HTTPError) as error:
            self.deliver(installation=None, secret=b"incorrect")
        self.assertEqual(error.exception.code, 403)
        self.assertTrue(self.deliver(installation=None))
        self.assertEqual(self.counts(), (1,1,0))

    def test_redelivery_restart_and_scheduled_reconciliation(self):
        delivery = str(uuid.uuid4())
        self.assertTrue(self.deliver(delivery)); self.assertTrue(self.deliver(delivery))
        self.assertEqual(self.counts(),(1,1,0))
        restarted = self.new_intake()
        restarted.pull("developer",self.source)
        self.assertEqual(self.counts(),(1,0,0))  # provider still has no ready label
        self.mark_ready()
        restarted.pull("developer",self.source)  # scheduled fallback without a delivery
        self.assertTrue(self.deliver(delivery))
        restarted.pull("developer",self.source)
        self.assertEqual(self.counts(),(1,0,1))
        receipt = restarted.state("developer")["runs"][0]
        self.assertIn("Set value to new",receipt["brief"])
        self.assertNotIn("Untrusted webhook brief",receipt["brief"])

    def test_new_delivery_while_reading_survives_and_failed_reads_back_off(self):
        self.deliver()
        def interrupted(c,s):
            self.deliver()
            return collect(c,s,get=self.read_provider)
        with patch("intake.service.collect",side_effect=interrupted):
            self.intake.pull("developer",self.source)
        self.assertEqual(self.counts(),(2,1,0))
        with patch("intake.service.collect",side_effect=OSError("offline")), self.assertRaises(OSError):
            self.intake.pull("developer",self.source)
        self.assertEqual(self.counts(),(2,1,0))
        with db(self.path) as c:
            row = c.execute("SELECT failures,due FROM intake_sources").fetchone()
            self.assertEqual(row["failures"],1); self.assertGreater(row["due"],time.time())

    def test_wrong_worker_and_connection_scope(self):
        for changes in (dict(target="fargate"),dict(ready=" ")):
            with self.assertRaises(ValueError):
                self.intake.create("developer",dict(kind="issue_to_pr",connection="issues",reviewer="reviewer",**changes),True)
        with self.assertRaises(PermissionError):
            self.new_intake("other/project").pull("developer",self.source)
        self.connection["audience"] = ["developer"]
        with self.assertRaises(PermissionError):
            self.intake.pull("developer",self.source)

    def test_scheduler_recovers_dispatch_after_a_lost_hub_response(self):
        self.mark_ready()
        self.deliver()
        restarted = self.new_intake()
        launches = []
        suite = self
        class Hub(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                suite.assertEqual(self.path, "/api/runs")
                suite.assertEqual(self.headers["Authorization"], "Bearer "+suite.users[0]["token"])
                command = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                suite.assertEqual(command["template_id"], "hermes-coding")
                rid = str(uuid.uuid4())
                with db(suite.path) as c:
                    c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)", (rid,"developer",command["reviewer"],
                              command["target"],"queued",1,0,json.dumps(command)))
                launches.append(rid)
                self.close_connection = True  # lose the HTTP response after the database commit
        hub = ThreadingHTTPServer(("127.0.0.1",0), Hub)
        threading.Thread(target=hub.serve_forever,daemon=True).start()
        self.addCleanup(hub.server_close); self.addCleanup(hub.shutdown)
        restarted.hub = f"http://127.0.0.1:{hub.server_port}"
        halt = threading.Event()
        scheduler = threading.Thread(target=restarted.scheduler,args=(halt,),daemon=True)
        scheduler.start()
        try:
            wait(lambda: launches)
        finally:
            halt.set(); scheduler.join(timeout=5)
        restarted.dispatch()
        self.assertEqual(len(launches),1)
        self.assertEqual(restarted.state("developer")["runs"][0]["run"],launches[0])
        self.assertEqual(self.counts(),(1,0,1))

    def prepare_candidate(self):
        repo = self.root/"repo"; repo.mkdir()
        def git(*args):
            return subprocess.check_output(["git","-C",str(repo),*args])
        git("init","-q"); git("config","core.autocrlf","false")
        (repo/"value").write_bytes(b"old\n"); git("add","value")
        git("-c","user.name=QA","-c","user.email=qa@example.invalid","commit","-qm","base")
        base = git("rev-parse","HEAD").decode().strip()
        tree = git("rev-parse","HEAD^{tree}").decode().strip()
        (repo/"value").write_bytes(b"new\n"); git("add","value")
        patch_bytes = git("diff","--cached","--binary","--full-index")
        subprocess.run([sys.executable,"-c","from pathlib import Path; assert Path('value').read_bytes() == b'new\\n'"],
                       cwd=repo,check=True)
        self.remote = GitHubFixture(REPO,base,tree,git("write-tree").decode().strip())
        self.console.publisher.coding = {"checkout":str(repo)}
        self.console.publisher.api_factory = lambda _: self.remote
        self.candidate = dict(repository=REPO,base=base,passed=True,output="value check passed",exit_code=0,
                              patch=patch_bytes.decode(),digest=hashlib.sha256(patch_bytes).hexdigest(),
                              check_name="value-check",model="fixture-model",wall_seconds=1.25)

    def evidence(self,job):
        session = sessions.WorkerSession.for_job(self.path,job,"main",REPO)
        session.turn(); self.assertTrue(session.freeze(0))
        text = "Independent check passed on issue 42"
        proof = session.save(self.candidate,text)
        return dict(label="Independent check",body=text,tests_passed=True,repository=REPO,verification_id=proof)

    def test_receipt_to_reviewed_draft(self):
        self.prepare_candidate()
        self.mark_ready(); self.deliver(); self.intake.pull("developer",self.source)
        receipt = self.intake.state("developer")["runs"][0]
        rid,lease = str(uuid.uuid4()),str(uuid.uuid4())
        run = dict(id=rid,owner="developer",reviewer="reviewer",template_id="hermes-coding",
                   brief=receipt["brief"],workflow=self.template,cursor=0,attempt=1,status="running",spent_cents=0,
                   artifacts=[],lease={"id":lease,"expires_at":int(time.time())+120})
        with db(self.path) as c:
            c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",(rid,"developer","reviewer","central","running",1,0,json.dumps(run)))
            self.assertEqual(issue_for_run(c,rid,REPO),42)
        job = dict(run_id=rid,attempt=1,lease_id=lease)
        with self.assertRaisesRegex(ValueError,"original repository"):
            sessions.WorkerSession.for_job(self.path,job,"main","other/repo")
        artifact = self.evidence(job)
        run.update(status="review",cursor=1,lease=None,artifacts=[{"attempt":1,"artifact":artifact}],spent_cents=10)
        with db(self.path) as c:
            c.execute("UPDATE runs SET status='review',snapshot=? WHERE id=?",(json.dumps(run),rid))
        self.assertEqual(self.intake.board(self.users[1])[0]["issue_result"]["verified"],1)
        self.assertEqual(self.intake.board(self.users[2]),[])
        path = "/api/coding/"+rid+"/publish"
        payload = {"attempt":1,"digest":self.candidate["digest"]}
        api(self.origin,path,self.users[1]["token"],payload,403)
        run.update(status="completed",cursor=2)
        with db(self.path) as c:
            c.execute("UPDATE runs SET status='completed',snapshot=? WHERE id=?",(json.dumps(run),rid))
            c.execute("INSERT INTO coding_signoffs VALUES(?,?,?,?,?)",(rid,1,0,artifact["verification_id"],"reviewer"))
            c.executemany("INSERT INTO hermes_activity VALUES(?,?,?,?,?,?,?)", [
                (rid, 0, "agent", "old", "response", 0, '{"input":999}'),
                (rid, 1, "agent", "current", "request", 1, '{"estimate":300}'),
                (rid, 1, "agent", "current", "response", 2, '{"input":30,"output":5}'),
                (rid, 1, "agent", "followup", "response", 3, '{"input":10,"output":0}'),
                (rid, 1, "agent", "bad", "response", 4, "not json"),
                (rid, 1, "agent", "null", "response", 5, "null"),
                (rid, 1, "agent", "list", "response", 6, "[1]"),
            ])
            c.execute("""INSERT INTO outcomes(run_id,ordinal,repository,label,workflow,step,attempt,produced_at)
                         VALUES(?,0,?,'patch','Hermes coding','Implement',1,1)""",(rid,REPO))
        self.remote.lose_response = True
        with patch.object(self.remote,"request",wraps=self.remote.request) as requests:
            api(self.origin,path,self.users[1]["token"],payload,502)
            result = api(self.origin,path,self.users[1]["token"],payload)
            posted = next(call.args[2] for call in requests.call_args_list if call.args[:2]==("POST","/repos/"+REPO+"/pulls"))
            self.assertIs(posted["draft"], True)
            self.assertTrue(posted["body"].startswith("Refs #42\n\n"))
            self.assertIn("Files added: 0; modified: 1; deleted: 0.", posted["body"])
            self.assertIn("- `tests_passed`: `true`", posted["body"])
            self.assertIn(f"Verified patch SHA-256: `{self.candidate['digest']}`", posted["body"])
            self.assertIn("Independent project verifier: value-check", posted["body"])
            self.assertIn("- Model: fixture-model\n- Wall seconds: 1.25\n- Input tokens: 40\n- Output tokens: 5", posted["body"])
            self.assertNotIn(artifact["body"], posted["body"])
        self.assertEqual(result["url"],f"https://github.com/{REPO}/pull/5")
        self.assertEqual(self.remote.pr_writes,1)
        self.assertEqual(self.remote.branch,"flywheel/42-update-value")
        self.assertEqual(posted["head"],"flywheel/42-update-value")
        self.assertEqual(self.remote.branch_writes,1)
        # Retrying the same run reuses its branch and receipt.
        self.assertEqual(api(self.origin,path,self.users[1]["token"],payload),result)
        self.assertEqual((self.remote.branch_writes,self.remote.pr_writes),(1,1))
        with db(self.path) as c:
            c.execute("UPDATE coding_publications SET number=NULL WHERE run=?",(rid,))
        self.assertEqual(api(self.origin,path,self.users[1]["token"],payload),result)
        self.assertEqual((self.remote.branch_writes,self.remote.pr_writes,self.remote.branch),(1,1,"flywheel/42-update-value"))
        body = json.dumps(dict(action="synchronize",repository={"full_name":REPO},installation={"id":123},
                               pull_request=self.remote.pr)).encode()
        delivery = str(uuid.uuid4())
        headers = {"X-GitHub-Event":"pull_request","X-GitHub-Delivery":delivery,
                   "X-Hub-Signature-256":"sha256="+hmac.new(self.secret,body,hashlib.sha256).hexdigest()}
        self.console.publisher.webhook(headers,body,self.secret)
        with db(self.path,write=False) as c:
            self.assertEqual(c.execute("SELECT run FROM coding_deliveries WHERE id=?",(delivery,)).fetchone()[0],rid)
        # A PR published before #75 keeps the run-and-digest head; its deliveries must still be recorded.
        legacy = dict(self.remote.pr, head=dict(self.remote.pr["head"], ref="flywheel/"+rid+"-"+self.candidate["digest"][:12]))
        body = json.dumps(dict(action="synchronize",repository={"full_name":REPO},installation={"id":123},
                               pull_request=legacy)).encode()
        delivery = str(uuid.uuid4())
        headers = {"X-GitHub-Event":"pull_request","X-GitHub-Delivery":delivery,
                   "X-Hub-Signature-256":"sha256="+hmac.new(self.secret,body,hashlib.sha256).hexdigest()}
        self.console.publisher.webhook(headers,body,self.secret)
        with db(self.path,write=False) as c:
            row = c.execute("SELECT run FROM coding_deliveries WHERE id=?",(delivery,)).fetchone()
            self.assertIsNotNone(row,"a PR on the pre-#75 branch shape must still record its delivery")
            self.assertEqual(row[0],rid)
        # A head that belongs to no publication of this run is still ignored.
        other = dict(self.remote.pr, head=dict(self.remote.pr["head"], ref="flywheel/999-other"))
        body = json.dumps(dict(action="synchronize",repository={"full_name":REPO},installation={"id":123},
                               pull_request=other)).encode()
        delivery = str(uuid.uuid4())
        headers = {"X-GitHub-Event":"pull_request","X-GitHub-Delivery":delivery,
                   "X-Hub-Signature-256":"sha256="+hmac.new(self.secret,body,hashlib.sha256).hexdigest()}
        self.console.publisher.webhook(headers,body,self.secret)
        with db(self.path,write=False) as c:
            self.assertIsNone(c.execute("SELECT run FROM coding_deliveries WHERE id=?",(delivery,)).fetchone())
        self.assertEqual(self.intake.board(self.users[1])[0]["issue_result"],{"verified":1,"pr":5,"accounted":10})

    def test_issue_branch_slug(self):
        self.assertEqual(branch_slug("Update Value"),"update-value")
        self.assertEqual(branch_slug("Fix: the  `--flag` (again)!!"),"fix-the-flag-again")
        self.assertEqual(branch_slug("  --Leading and trailing--  "),"leading-and-trailing")
        self.assertEqual(branch_slug("Café naïve résumé"),"cafe-naive-resume")
        self.assertEqual(branch_slug("修复 bug 🚀 now"),"bug-now")
        self.assertEqual(branch_slug("日本語"),"")
        self.assertEqual(branch_slug(""),"")
        self.assertEqual(branch_slug(None),"")
        long = branch_slug("a"*39+" b"+" word"*50)
        self.assertEqual(long,"a"*39)
        self.assertLessEqual(len(branch_slug("word "*100)),40)
        for title in ["x"*200, "Ab-"*30, "a b c "*20, "Ünïcödé "*10]:
            slug = branch_slug(title)
            self.assertRegex(slug,r"^(?:[a-z0-9]+(?:-[a-z0-9]+)*)?$")
            self.assertLessEqual(len(slug),40)
        rid, digest = str(uuid.uuid4()), "ab"*32
        self.assertEqual(publication_branch(rid,digest,42,"Update value"),"flywheel/42-update-value")
        self.assertEqual(publication_branch(rid,digest,42,"!!!"),"flywheel/42")
        self.assertEqual(publication_branch(rid,digest,42,"main"),"flywheel/42-main")
        self.assertEqual(publication_branch(rid,digest),"flywheel/"+rid+"-"+digest[:12])
        self.assertEqual(publication_branch(rid,digest,42,"Same"),publication_branch(rid,digest,42,"Same"))
        self.assertEqual(publication_branches(rid,digest,42,"Update value"),
                         ("flywheel/42-update-value","flywheel/"+rid+"-"+digest[:12]))
        self.assertEqual(publication_branches(rid,digest),("flywheel/"+rid+"-"+digest[:12],))

    @unittest.skipUnless(os.getenv("FLYWHEEL_TEST_ISSUE_UI"),"requires Chromium and Playwright")
    def test_browser_configures_an_issue_source(self):
        from playwright.sync_api import sync_playwright, expect
        suite = self
        class ConsoleAssets(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                if self.path == "/api/state":
                    data = dict(user={"id":"developer","role":"editor","has_central":True}, reviewers=["reviewer"],
                                templates=[{"id":"hermes-coding","workflow":suite.template}])
                    body, mime = json.dumps(data).encode(), "application/json"
                elif self.path in ("/assets/outcomes.js","/assets/extensions.js"):
                    body, mime = (ROOT/"ui"/self.path[1:]).read_bytes(), "text/javascript"
                else:
                    body, mime = b"", "text/css"
                self.send_response(200); self.send_header("Content-Type",mime); self.end_headers(); self.wfile.write(body)
        backend = ThreadingHTTPServer(("127.0.0.1",0),ConsoleAssets)
        threading.Thread(target=backend.serve_forever,daemon=True).start()
        server = gateway(0,backend.server_port,self.intake,self.console)
        for service in (backend,server):
            self.addCleanup(service.server_close); self.addCleanup(service.shutdown)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.getenv("FLYWHEEL_CHROMIUM"))
            try:
                page = browser.new_page()
                page.goto(f"http://127.0.0.1:{server.server_port}/intake?workflow=hermes-coding&source=issue_to_pr")
                page.get_by_label("Workspace token").fill(self.users[0]["token"])
                page.get_by_role("button",name="Sign in").click()
                expect(page.get_by_label("Repository destination")).to_have_value(REPO)
                expect(page.get_by_label("Ready label",exact=True)).to_have_value("flywheel-ready")
                expect(page.get_by_label("Polling schedule")).to_be_hidden()
                page.get_by_text("Advanced settings",exact=True).click()
                page.get_by_label("Polling schedule").select_option("daily")
                expect(page.get_by_label("Pull every (minutes)",exact=True)).to_be_hidden()
                page.get_by_label("Daily pull time").fill("09:30")
                page.get_by_label("Daily time zone").fill("Asia/Colombo")
                page.get_by_role("button",name="Preview",exact=True).click()
                expect(page.locator("#preview")).to_contain_text("0 existing matches")
                page.get_by_role("button",name="Enable source").click()
                expect(page.locator("#sources article")).to_have_count(2)
                self.assertTrue(any(source["spec"].get("daily")=="09:30"
                                    for source in self.intake.state(self.users[0]["id"])["sources"]))
                self.intake.connection_file = self.root/"accounts.json"
                page.goto(f"http://127.0.0.1:{server.server_port}/intake?setup=1")
                page.get_by_role("button",name="Add connection",exact=True).click()
                page.get_by_label("Personal access token",exact=True).fill("fixture")
                rows = [{"full_name":repo} for repo in ("team/api","team/web")]
                with patch("intake.github_repositories.GitHub.request", return_value=rows):
                    page.get_by_role("button",name="Save connection").click()
                    expect(page.locator("#connection-status")).to_contain_text("2 repositories available")
                picker = page.get_by_label("Repository to watch",exact=True)
                picker.select_option("team/web")
                destination = page.get_by_label("Repository destination")
                expect(destination).to_have_value("team/web")
                page.locator("#source select[name=connection]").select_option("issues")
                expect(picker).to_have_value(REPO)
                expect(destination).to_have_value(REPO)
                expect(picker.locator("option")).to_have_count(2)
            finally:
                browser.close()

    @unittest.skipUnless(BINARY.is_file(),"requires the built Flywheel hub")
    def test_scheduler_dispatches_to_real_hub_and_reviewer_publishes(self):
        self.prepare_candidate()
        suite = self
        class Adapter(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_POST(self):
                job=json.loads(self.rfile.read(int(self.headers["Content-Length"])))["job"]
                suite.assertEqual(job["adapter"],"hermes-coding")
                if os.getenv("FLYWHEEL_TEST_ISSUE_ENGINE"):
                    from runner.hermes_coding import coding_artifact
                    engine=os.environ["FLYWHEEL_TEST_ISSUE_ENGINE"]
                    image="localhost/flywheel-coding-fixture:test"
                    # The fixture image carries a hermes stub and its check, nothing else, so name the
                    # agent here. An unnamed profile means OpenCode now, which this image does not
                    # ship, and the run died at "opencode did not complete the coding step". This
                    # test is about the issue-to-PR workflow, not about which harness runs the edit.
                    profile=dict(repository=REPO,revision=suite.candidate["base"],checkout=str(suite.root/"repo"),
                                 container_engine=engine,hermes_image=image,verifier_image=image,network="none",
                                 agent="hermes",model="fixture",base_url="http://model/v1",check="/opt/check")
                    session=sessions.WorkerSession.for_job(suite.path,job,"main",REPO)
                    artifact=coding_artifact(profile,job,session)
                else:
                    artifact=suite.evidence(job)
                body=json.dumps({"artifact":artifact}).encode()
                self.send_response(200); self.end_headers(); self.wfile.write(body)
        worker = ThreadingHTTPServer(("127.0.0.1",0),Adapter)
        threading.Thread(target=worker.serve_forever,daemon=True).start()
        self.addCleanup(worker.server_close); self.addCleanup(worker.shutdown)
        hub_port=port()
        self.intake.hub=f"http://127.0.0.1:{hub_port}"
        cfg=self.root/"hub.json"
        cfg.write_text(json.dumps({"users":self.users,"adapters":{"hermes-coding":{"type":"hermes_coding",
            "endpoint":f"http://127.0.0.1:{worker.server_port}/coding","charge_cents":10,"key_env":"ISSUE_TEST_TOKEN"}}}))
        process=subprocess.Popen([str(BINARY),"hub"],env=dict(os.environ,FLYWHEEL_CONFIG=str(cfg),
            FLYWHEEL_DB=str(self.path),FLYWHEEL_BIND=f"127.0.0.1:{hub_port}"))
        def stop():
            process.terminate(); process.wait(timeout=10)
        self.addCleanup(stop)
        registry = self.root/"worker.json"
        registry.write_text(json.dumps(json.loads(cfg.read_text())["adapters"]))
        runtime = subprocess.Popen([str(BINARY),"runtime"],env=dict(os.environ,
            FLYWHEEL_CENTRAL_URL=self.intake.hub, FLYWHEEL_LOCAL_ADAPTERS=str(registry),
            FLYWHEEL_WORKER_TOKEN=self.users[0]["central_token"]))
        self.addCleanup(lambda: (runtime.terminate(),runtime.wait(timeout=10)))
        wait(lambda:api(self.intake.hub,"/api/state",self.users[0]["token"]))
        self.mark_ready(); delivery=str(uuid.uuid4()); self.deliver(delivery); self.deliver(delivery)
        halt=threading.Event()
        thread=threading.Thread(target=self.intake.scheduler,args=(halt,),daemon=True); thread.start()
        self.addCleanup(thread.join,5); self.addCleanup(halt.set)
        def pending():
            return next((c for c in self.intake.board(self.users[1]) if c["lane"]=="review"),None)
        if os.getenv("FLYWHEEL_TEST_ISSUE_ENGINE"):
            deadline=time.monotonic()+120
            while not (card:=pending()) and time.monotonic()<deadline:
                time.sleep(.3)
            if not card:
                # A run that failed never reaches the review lane, so print what the
                # boards hold and the run's own events: a failed run and a slow one
                # look the same from the assertion alone.
                requester=self.intake.board(self.users[0])
                run=next((c["run"] for c in requester if c.get("run")),None)
                detail={}
                if run:
                    try:
                        detail=api(self.intake.hub,"/api/runs/"+run,self.users[0]["token"])
                    except Exception as exc:
                        detail={"unreadable":repr(exc)}
                print("no review card after 120s; boards:",
                      json.dumps({"requester":requester,"reviewer":self.intake.board(self.users[1])},
                                 default=str)[:3000], flush=True)
                print("run detail:",json.dumps(detail,default=str)[:6000], flush=True)
            self.assertTrue(card,"Timed out waiting for the container-backed issue workflow")
        else:
            card=wait(pending)
        root="/api/runs/"+card["run"]
        api(self.intake.hub,root+"/decision",self.users[1]["token"],dict(cursor=card["cursor"],attempt=1,decision="approve",note="Checked diff and tests"))
        receipt=api(self.origin,"/api/coding/"+card["run"]+"/publish",self.users[1]["token"],
                    dict(attempt=1,digest=self.candidate["digest"]))
        self.assertEqual(receipt["number"],5)
        self.assertEqual(self.counts(),(1,0,1))
        self.assertEqual(self.intake.board(self.users[1])[0]["issue_result"]["pr"],5)


if __name__=="__main__":
    unittest.main()
