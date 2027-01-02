"""Session and publication regressions. A stateful GitHub double never contacts a repository."""
import base64
import hashlib
import hmac
import json
import os
import shutil
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from concurrent.futures import ThreadPoolExecutor
from threading import Thread
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from intake.store import db
from runner import sessions
from runner.publisher import GitHub, Publisher, RemoteError, draft_pr_body
from runner.console_service import CodingConsole


class DraftBody(unittest.TestCase):
    def setUp(self):
        self.record = dict(
            issue=42, id="d783243f-9510-4214-9a16-ff4272195c18", digest="a" * 64,
            patch_summary=dict(added=1, modified=2, deleted=0),
            tests_passed=True, check_name="acceptance", model="openai/gpt-5",
            wall_seconds=12.5, usage=dict(input=100, output=20, total=120, cached=0),
        )

    def test_body_has_all_public_facts_in_order(self):
        self.assertEqual(draft_pr_body(self.record), "\n".join([
            "Refs #42", "", "## What changed", "",
            "Files added: 1; modified: 2; deleted: 0.", "", "## Verification", "",
            "- `tests_passed`: `true`", "- Check: Independent project verifier: acceptance",
            "", "## Run details", "", f"- Run id: `{self.record['id']}`",
            f"- Verified patch SHA-256: `{self.record['digest']}`", "- Harness: Hermes",
            "- Model: openai/gpt-5", "- Wall seconds: 12.5", "- Input tokens: 100",
            "- Output tokens: 20", "- Total tokens: 120", "- Cached tokens: 0",
        ]))

    def test_unrelated_private_fields_are_not_published(self):
        secret = "fake-secret-do-not-publish"
        private_record = dict(self.record, unrelated={"credential": secret},
                              owner="personal-account-name", patch=secret, output=secret,
                              usage=dict(self.record["usage"], token=secret))
        body = draft_pr_body(private_record)
        self.assertNotIn(secret, body)
        self.assertNotIn(private_record["owner"], body)
        self.assertEqual(body, draft_pr_body(self.record))

    def test_absent_metrics_and_issue_are_omitted(self):
        body = draft_pr_body(dict(self.record, issue=None, wall_seconds=None, usage={},
                                  verification="patch", tests_passed=True))
        self.assertTrue(body.startswith("## What changed"))
        # A patch-only pass must not read as a test pass.
        self.assertIn("`tests_passed`: `not run`", body)
        self.assertNotIn("`true`", body)
        self.assertIn("Check: Independent patch check", body)
        self.assertNotIn("acceptance", body)
        self.assertNotIn("Wall seconds", body)
        self.assertNotIn("tokens:", body)


class LeaseHeartbeat(unittest.TestCase):
    """The worker's own heartbeat is what keeps a long run alive."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "hub.sqlite"
        with db(self.path) as c:
            c.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
        sessions.initialize(self.path)
        now = int(time.time())
        self.run = dict(status="running", attempt=1, lease=dict(
            id="claim", claimed_at=now, expires_at=now + 2, renew_until=now + 60))
        with db(self.path) as c:
            c.execute("INSERT INTO runs VALUES (?,?)", ("run", json.dumps(self.run)))
        self.worker = sessions.WorkerSession(
            self.path, dict(run_id="run", attempt=1, lease_id=hashlib.sha256(b"claim").hexdigest()))

    def test_heartbeat_keeps_the_lease_past_its_original_expiry(self):
        with patch.object(sessions, "HEARTBEAT_SECONDS", 0.2):
            with self.worker.heartbeat(60, "a1"):
                time.sleep(3)  # the claim's own expiry was two seconds in
                self.worker.check()
                with db(self.path, write=False) as c:
                    lease = json.loads(c.execute("SELECT snapshot FROM runs").fetchone()[0])["lease"]
                self.assertGreater(lease["expires_at"], self.run["lease"]["expires_at"])

    def test_without_the_heartbeat_the_same_lease_expires(self):
        time.sleep(3)
        with self.assertRaises(sessions.LeaseExpired):
            self.worker.check()


class GitHubFixture:
    def __init__(self,owner,base,tree,target):
        self.repo,self.base,self.tree,self.target=owner,base,tree,target
        self.branch=self.pr=None
        self.head="b"*40
        self.branch_writes=self.pr_writes=0
        self.lose_response=self.move_base=False

    def authenticate(self):
        pass

    def request(self,method,path,body=None):
        path=path.removeprefix("/repos/"+self.repo)
        if method=="GET":
            if path=="/git/commits/"+self.base:
                return {"tree":{"sha":self.tree}}
            if path=="/git/commits/"+self.head:
                return {"parents":[{"sha":self.base}],"tree":{"sha":self.target}}
            if path=="/git/ref/heads/main":
                return {"object":{"sha":"f"*40 if self.move_base else self.base}}
            if path.startswith("/git/ref/heads/flywheel/"):
                if not self.branch:
                    raise RemoteError(404)
                return {"object":{"sha":self.head}}
            if path.startswith("/pulls?"):
                return [self.pr] if self.pr else []
        if path=="/git/blobs":
            payload=base64.b64decode(body["content"])
            return {"sha":hashlib.sha1(b"blob "+str(len(payload)).encode()+b"\0"+payload).hexdigest()}
        if path=="/git/trees":
            assert body["base_tree"]==self.tree
            assert body["tree"][0]["path"]=="value"
            return {"sha":self.target}
        if path=="/git/commits":
            assert body["tree"]==self.target and body["parents"]==[self.base]
            assert body["author"]==body["committer"]
            assert body["author"]["email"]=="publisher@flywheel.invalid"
            return {"sha":self.head}
        if path=="/git/refs":
            self.branch=body["ref"].removeprefix("refs/heads/")
            self.branch_writes+=1
            return {"object":{"sha":self.head}}
        if path=="/pulls":
            assert body["draft"] is True and body["head"]==self.branch
            self.pr_writes+=1
            self.pr=dict(number=5,head=dict(ref=self.branch,sha=self.head,repo={"full_name":self.repo}),
                         base={"ref":"main"})
            if self.lose_response:
                self.lose_response=False
                raise TimeoutError("Lost response after GitHub accepted the request")
            return self.pr
        raise AssertionError((method,path))


class PhaseTwo(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.dir=Path(tmp.name)
        self.path=self.dir/"hub.sqlite"
        with db(self.path) as c:
            c.executescript((ROOT/"db/schema.sql").read_text())
        sessions.initialize(self.path)
        self.rid=str(uuid.uuid4()); self.lease=str(uuid.uuid4())
        self.owner={"id":"developer","role":"editor"}; self.reviewer={"id":"reviewer","role":"reviewer"}
        self.repo="acme/example"
        self.run=dict(id=self.rid,owner="developer",reviewer="reviewer",attempt=1,status="running",artifacts=[],
                      template_id="hermes-coding",lease={"id":self.lease,"expires_at":int(time.time())+120})
        self.write()
        self.worker=sessions.WorkerSession(self.path,{"run_id":self.rid,"attempt":1,"lease_id":self.lease},"main")

    def write(self):
        with db(self.path) as c:
            c.execute("""INSERT INTO runs VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                         snapshot=excluded.snapshot,status=excluded.status""",
                      (self.rid,"developer","reviewer","central",self.run["status"],1,0,json.dumps(self.run)))

    def prepare(self):
        gitdir=self.dir/"repo";gitdir.mkdir()
        def git(*args):
            return subprocess.check_output(["git","-C",str(gitdir),*args]).decode().strip()
        git("init","-q");(gitdir/"value").write_bytes(b"old\n");git("add","value")
        git("-c","user.name=QA","-c","user.email=q@example.invalid","commit","-qm","base")
        base=git("rev-parse","HEAD");tree=git("rev-parse","HEAD^{tree}")
        (gitdir/"value").write_bytes(b"new\n");git("add","value")
        patch=subprocess.check_output(["git","-C",str(gitdir),"diff","--cached","--binary","--full-index"]).decode()
        self.remote=GitHubFixture(self.repo,base,tree,git("write-tree"))
        self.digest=hashlib.sha256(patch.encode()).hexdigest()
        candidate=dict(repository=self.repo,base=base,digest=self.digest,patch=patch,passed=True,output="ok",exit_code=0)
        proof=self.worker.save(candidate,"reviewed body")
        self.run["artifacts"]=[dict(attempt=1,artifact=dict(body="reviewed body",repository=self.repo,tests_passed=True,verification_id=proof))]
        self.run.update(status="completed",lease=None);self.write()
        with db(self.path) as c:
            c.execute("INSERT INTO coding_signoffs VALUES(?,?,?,?,?)",(self.rid,1,0,proof,"reviewer"))
            c.execute("INSERT INTO outcomes(run_id,ordinal,repository,label,workflow,step,attempt,produced_at) VALUES(?,?,?,?,?,?,?,?)",
                      (self.rid,0,self.repo,"patch","coding","check",1,1))
        self.publisher=Publisher(self.path,{"checkout":str(gitdir)},{"repository":self.repo,"base_branch":"main"},lambda _:self.remote)

    def publish(self):
        return self.publisher.publish(self.rid,self.reviewer,1,self.digest)

    def test_followup_delivery_and_freeze(self):
        self.assertEqual(self.worker.turn(),([],0))
        sessions.followup(self.path,self.rid,self.owner,1,"Please update the tests")
        self.assertFalse(self.worker.freeze(0))
        notes,through=self.worker.turn()
        self.assertEqual(notes,["Please update the tests"])
        self.assertTrue(self.worker.freeze(through))
        with self.assertRaises(sessions.Conflict):
            sessions.followup(self.path,self.rid,self.owner,1,"late")
        with self.assertRaises(PermissionError):
            sessions.view(self.path,self.rid,{"role":"viewer","id":"outsider"},True)

    def test_worker_stops_and_cancelled_run_cannot_publish(self):
        self.prepare()
        self.run.update(status="cancelled",lease=None);self.write()
        with self.assertRaises(sessions.Conflict):
            self.worker.check()
        with self.assertRaises(sessions.Conflict):
            self.publish()
        self.assertEqual(self.remote.branch_writes,0)

    def test_unauthorized_stale_or_changed_evidence_is_refused(self):
        self.prepare()
        with self.assertRaises(PermissionError):
            self.publisher.publish(self.rid,self.owner,1,self.digest)
        with self.assertRaises(sessions.Conflict):
            self.publisher.publish(self.rid,self.reviewer,1,"0"*64)
        with db(self.path) as c:
            c.execute("UPDATE coding_attempts SET candidate=json_set(candidate,'$.output','different')")
        with self.assertRaises(sessions.Conflict):
            self.publish()
        self.assertEqual(self.remote.branch_writes,0)

    def test_a_patch_only_candidate_cannot_publish_as_tested(self):
        self.prepare()
        artifact = self.run["artifacts"][0]["artifact"]
        # A patch-only run: the patch applied, the project tests never ran.
        artifact["tests_passed"] = False
        self.write()
        with self.assertRaises(sessions.Conflict):
            self.publish()
        self.assertEqual(self.remote.branch_writes, 0)
        # With the patch check recorded it may publish, still not as a tested run.
        artifact["patch_verified"] = True
        self.write()
        self.publish()
        self.assertEqual(self.remote.branch_writes, 1)

    def test_remote_base_move_blocks_first_write(self):
        self.prepare();self.remote.move_base=True
        with self.assertRaises(sessions.Conflict):
            self.publish()
        self.assertEqual(self.remote.branch_writes,0)

    def test_lost_response_recovers_same_pr_after_restart(self):
        self.prepare();self.remote.lose_response=True
        with self.assertRaises(TimeoutError):
            self.publish()
        self.publisher=Publisher(self.path,self.publisher.coding,self.publisher.cfg,lambda _:self.remote)
        self.assertEqual(self.publish()["number"],5)
        self.assertEqual(self.publish()["number"],5)
        self.assertEqual((self.remote.branch_writes,self.remote.pr_writes),(1,1))
        with db(self.path) as c:
            self.assertEqual(c.execute("SELECT pr_number FROM outcomes").fetchone()[0],5)

    def test_webhook_authentication_and_replay(self):
        self.prepare();self.publish()
        body=json.dumps({"repository":{"full_name":self.repo},"action":"closed","pull_request":self.remote.pr}).encode()
        secret=b"fixture signing secret"
        headers={"X-GitHub-Event":"pull_request","X-GitHub-Delivery":str(uuid.uuid4()),
                 "X-Hub-Signature-256":"sha256="+hmac.new(secret,body,hashlib.sha256).hexdigest()}
        with self.assertRaises(PermissionError):
            self.publisher.webhook(headers,body+b" ",secret)
        for _ in range(2): self.publisher.webhook(headers,body,secret)
        with db(self.path) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM coding_deliveries").fetchone()[0],1)

    def test_a_merged_self_build_pr_moves_the_pin_or_fails_loudly(self):
        from runner.hermes_coding import CodingError
        from runner.publisher import check_pin
        from runner.sessions import Conflict
        self.prepare();self.publish()
        checkout=self.publisher.coding["checkout"]
        def git(*args):
            return subprocess.check_output(["git","-C",checkout,"-c","user.name=QA","-c","user.email=q@example.invalid",*args],text=True).strip()
        git("branch","-M","main");git("remote","add","origin",checkout)
        old=git("rev-parse","HEAD")
        profile=self.dir/"coding.json";profile.write_text(json.dumps({"checkout":checkout,"revision":old}))
        self.publisher.coding["revision"]=old;self.publisher.profile_file=profile
        git("commit","-qm","merge","--allow-empty");merge=git("rev-parse","HEAD")
        secret=b"fixture signing secret"
        def deliver(sha):
            pr=dict(self.remote.pr,merged=True,merge_commit_sha=sha)
            body=json.dumps({"repository":{"full_name":self.repo},"action":"closed","pull_request":pr}).encode()
            headers={"X-GitHub-Event":"pull_request","X-GitHub-Delivery":str(uuid.uuid4()),
                     "X-Hub-Signature-256":"sha256="+hmac.new(secret,body,hashlib.sha256).hexdigest()}
            return self.publisher.webhook(headers,body,secret)
        self.assertTrue(deliver(merge)["accepted"])
        self.assertEqual(self.publisher.coding["revision"],merge)
        self.assertEqual(json.loads(profile.read_text())["revision"],merge)
        self.assertEqual(git("rev-parse","refs/remotes/origin/main"),merge)
        check_pin(self.publisher.coding,self.publisher.cfg)
        missing="f"*40
        with self.assertLogs("runner.publisher",level="ERROR"), self.assertRaises(CodingError) as failed:
            deliver(missing)
        for text in (merge,missing,"main"):
            self.assertIn(text,str(failed.exception))
        self.assertEqual(self.publisher.coding["revision"],merge)  # never half-moved
        with self.assertRaises(Conflict) as refused:
            check_pin(self.publisher.coding,self.publisher.cfg)
        for text in (merge,missing,"main","Re-pin the coding profile"):
            self.assertIn(text,str(refused.exception))

    def test_console_built_publisher_writes_the_moved_pin_into_the_console_profile(self):
        self.prepare();self.publish()
        checkout=self.publisher.coding["checkout"]
        def git(*args):
            return subprocess.check_output(["git","-C",checkout,"-c","user.name=QA","-c","user.email=q@example.invalid",*args],text=True).strip()
        git("branch","-M","main");git("remote","add","origin",checkout)
        old=git("rev-parse","HEAD")
        coding=dict(checkout=checkout,repository=self.repo,revision=old)
        worker=self.dir/"worker.json";worker.write_text(json.dumps(coding))
        store=self.dir/"publisher.json"
        store.write_text(json.dumps({"auth_method":"pat","pat":"test-personal-token","repository":self.repo,"base_branch":"main",
                                     "webhook_secret":"not-a-credential-fixture-value-for-coding-phase2-tests"}))
        console=CodingConsole(self.path,coding,profile_file=worker,publisher_file=store)
        self.assertEqual(console.publisher.profile_file,worker)
        git("commit","-qm","merge","--allow-empty");merge=git("rev-parse","HEAD")
        pr=dict(self.remote.pr,merged=True,merge_commit_sha=merge)
        body=json.dumps({"repository":{"full_name":self.repo},"action":"closed","pull_request":pr}).encode()
        headers={"X-GitHub-Event":"pull_request","X-GitHub-Delivery":str(uuid.uuid4()),
                 "X-Hub-Signature-256":"sha256="+hmac.new(console.secret,body,hashlib.sha256).hexdigest()}
        self.assertTrue(console.publisher.webhook(headers,body,console.secret)["accepted"])
        self.assertEqual(json.loads(worker.read_text())["revision"],merge)
        # The operator-config construction carries the same profile file.
        (self.dir/"token").write_text("test-personal-token\n")
        config=self.dir/"operator.json"
        config.write_text(json.dumps(dict(auth_method="pat",token_file="token",base_branch="main")))
        self.assertEqual(CodingConsole(self.path,coding,config,profile_file=worker).publisher.profile_file,worker)

    def test_deleted_branch_after_ambiguous_write_keeps_original_pr(self):
        self.prepare()
        self.remote.lose_response=True
        with self.assertRaises(TimeoutError):
            self.publish()
        self.remote.branch=None
        self.assertEqual(self.publish()["number"],5)
        self.assertEqual((self.remote.branch_writes,self.remote.pr_writes),(1,1))

    def test_pat_publisher_verifies_reloads_and_publishes_reviewed_patch(self):
        self.prepare()
        coding = dict(self.publisher.coding, repository=self.repo)
        worker = self.dir/"worker.json"
        worker.write_text(json.dumps(coding))
        store = self.dir/"publisher.json"
        def console():
            return CodingConsole(self.path, coding, profile_file=worker, publisher_file=store)
        route = "/api/coding/publisher"
        payload = dict(action="connect", auth_method="pat", repository=self.repo, pat="test-personal-token")
        calls = []
        def request(api, method, path, body=None):
            self.assertEqual(api.token, payload["pat"])
            calls.append((method, path))
            if path == "/repos/"+self.repo:
                return {"default_branch":"main", "permissions":{"push":True}}
            if path.endswith("/pulls?per_page=1"):
                return []
            return self.remote.request(method, path, body)
        with patch.object(GitHub, "request", new=request):
            service = console()
            view = service.route("POST",route,payload,self.owner,local=True)
            self.assertEqual(view["auth_method"], "pat")
            self.assertTrue(view["pending"])
            self.assertNotIn(payload["pat"],json.dumps(view))
            self.assertTrue(all(method == "GET" for method, path in calls))
            from intake.service import Intake
            accounts = Intake(self.path, {"users":[self.owner]}, {}, "", connection_file=self.dir/"accounts.json")
            def account(repo):
                return accounts.save_connection(self.owner["id"], dict(provider="github",repositories=repo,
                                                                       token=payload["pat"]))["name"]
            allowed, other = account(self.repo), account("other/repo")
            reuse = dict(action="connect", repository=self.repo, connection=allowed)
            view = service.route("POST",route,reuse,self.owner,local=True,intake=accounts)
            self.assertEqual([choice["id"] for choice in view["connections"]], [allowed])
            self.assertNotIn(payload["pat"],json.dumps(view))
            with self.assertRaises(PermissionError):
                service.route("POST",route,{**reuse,"connection":other},self.owner,local=True,intake=accounts)
            with self.assertRaises(PermissionError):
                service.route("POST",route,reuse,{"id":"other","role":"admin"},local=True,intake=accounts)
            with patch.object(GitHub,"request",side_effect=RemoteError(401)):
                with self.assertRaisesRegex(ValueError,"GitHub rejected the token"):
                    service.route("POST",route,dict(payload,pat="bad"),self.owner,local=True)
            active = console()
            self.assertEqual(active.publisher.cfg["pat"], payload["pat"])
            self.assertFalse(active.route("POST",route,dict(payload, pat=""),self.owner,local=True)["pending"])
            with self.assertRaises(PermissionError):
                active.publisher.publish(self.rid,self.owner,1,self.digest)
            self.assertEqual(active.publisher.publish(self.rid,self.reviewer,1,self.digest)["number"],5)
            self.assertEqual((self.remote.branch_writes,self.remote.pr_writes),(1,1))
        # Token-based operator profiles do not need OpenSSL or an installation ID.
        (self.dir/"token").write_text(payload["pat"]+"\n")
        config = self.dir/"operator.json"
        config.write_text(json.dumps(dict(auth_method="pat",token_file="token",base_branch="main")))
        operator = CodingConsole(self.path, coding, config)
        self.assertIsNone(operator.secret)
        self.assertEqual(operator.publisher.cfg["pat"],payload["pat"])

    @unittest.skipUnless(shutil.which("openssl"), "requires OpenSSL")
    def test_local_publisher_setup_discovers_target_and_stages_credentials(self):
        worker = self.dir / "hermes-worker.json"
        worker.write_text(json.dumps({"repository":self.repo}))
        storage = self.dir / "private" / "publisher.json"
        def console(repo):
            return CodingConsole(self.path, {"repository":repo}, profile_file=worker, publisher_file=storage)
        service = console(self.repo)
        route = "/api/coding/publisher"
        pem = subprocess.check_output(["openssl","genrsa","2048"], stderr=subprocess.DEVNULL, text=True)
        secret = "a-test-webhook-signing-secret"
        payload = dict(action="connect", repository=self.repo, app_id="10", private_key_pem=pem,
                       webhooks=True, webhook_secret=secret)
        for user, local in ((self.owner,False),(self.reviewer,True)):
            with self.assertRaises(PermissionError):
                service.route("POST",route,payload,user,local=local)
        replies = [{"id":30,"permissions":{"contents":"write","pull_requests":"write"}},
                   {"token":"fixture-installation-token"},{"default_branch":"trunk"}]
        with patch.object(GitHub,"request",side_effect=replies) as request:
            view = service.route("POST",route,payload,self.owner,local=True)
            self.assertEqual(request.call_args_list[0].args, ("GET","/repos/acme/example/installation"))
            self.assertEqual(request.call_args_list[1].args[1], "/app/installations/30/access_tokens")
        self.assertTrue(view["pending"])
        self.assertFalse(view["active"])
        self.assertEqual(view["base_branch"], "trunk")
        self.assertNotIn("PRIVATE KEY", json.dumps(view))
        self.assertNotIn(secret,json.dumps(view))
        if os.name != "nt":
            self.assertEqual(storage.stat().st_mode & 0o777, 0o600)
        original = storage.read_bytes()
        self.assertNotIn(b"fixture-installation-token", original)
        with patch.object(GitHub,"request",side_effect=RemoteError(404)):
            with self.assertRaisesRegex(ValueError,"Install the GitHub App"):
                service.route("POST",route,payload,self.owner,local=True)
        self.assertEqual(storage.read_bytes(), original)
        active = console(self.repo)
        self.assertEqual(active.secret, secret.encode())
        self.assertEqual(active.publisher.cfg["installation_id"], 30)
        self.assertFalse(active.route("GET",route,{},self.owner,local=True)["pending"])
        self.assertIsNone(console("acme/different").publisher)
        view = active.route("POST",route,{"action":"disconnect"},self.owner,local=True)
        self.assertTrue(view["pending"])
        self.assertIsNone(console(self.repo).publisher)

    @unittest.skipUnless(shutil.which("openssl"), "requires OpenSSL")
    def test_scoped_installation_authentication(self):
        key=self.dir/"key.pem"; pub=self.dir/"public.pem"
        subprocess.run(["openssl","genrsa","-out",str(key),"2048"],capture_output=True,check=True)
        subprocess.run(["openssl","pkey","-in",str(key),"-pubout","-out",str(pub)],capture_output=True,check=True)
        client=GitHub(dict(private_key=str(key),app_id=10,installation_id=20,repository=self.repo))
        with patch.object(client,"request",return_value={"token":"fixture"}) as request:
            client.authenticate()
        method,path,body=request.call_args.args
        self.assertEqual((method,path),("POST","/app/installations/20/access_tokens"))
        self.assertEqual(body,{"repositories":["example"],"permissions":{"contents":"write","pull_requests":"write"}})
        header,claims,sig=request.call_args.kwargs["token"].split(".")
        decode=lambda part:base64.urlsafe_b64decode(part+"="*(-len(part)%4))
        self.assertEqual(json.loads(decode(claims))["iss"],"10")
        signature=self.dir/"signature";signature.write_bytes(decode(sig))
        subprocess.run(["openssl","dgst","-sha256","-verify",str(pub),"-signature",str(signature)],
                       input=(header+"."+claims).encode(),check=True,capture_output=True)
        self.assertEqual(client.token,"fixture")

    @unittest.skipIf(os.name=="nt","POSIX executable fixture")
    def test_stop_terminates_the_active_container_command(self):
        from runner.hermes_coding import CodingError,coding_artifact
        self.prepare()
        self.run.update(status="running",lease={"id":self.lease,"expires_at":int(time.time())+120})
        self.write()
        tools=self.dir/"bin";tools.mkdir()
        marker=self.dir/"agent-started";removed=self.dir/"removed"
        docker=tools/"docker"
        docker.write_text("#!"+sys.executable+"\n"+(
            "import sys,time\nfrom pathlib import Path\n"
            "if sys.argv[1]=='rm':Path(%r).write_text(sys.argv[-1])\n"
            "if '--name' in sys.argv and sys.argv[sys.argv.index('--name')+1].endswith('-agent'):\n"
            " Path(%r).touch()\n time.sleep(30)\n" % (str(removed),str(marker))))
        docker.chmod(0o755)
        profile=dict(self.publisher.coding,repository=self.repo,revision=self.remote.base,
                     verifier_image="verifier",hermes_image="hermes",model="fixture",network="none",
                     base_url="http://model/v1",check="/opt/check",
                     agent_seconds=2700,idle_seconds=600,job_seconds=3300)
        job=dict(instruction="edit",brief="edit",feedback="",previous=None)
        with patch.dict(os.environ,PATH=str(tools)+os.pathsep+os.environ["PATH"]), ThreadPoolExecutor(1) as pool:
            future=pool.submit(coding_artifact,profile,job,self.worker)
            limit=time.monotonic()+6
            while not marker.exists() and time.monotonic()<limit:
                time.sleep(.05)
            self.assertTrue(marker.exists())
            self.run.update(status="cancelled",lease=None);self.write()
            with self.assertRaises(CodingError):
                future.result(timeout=5)
        self.assertTrue(removed.read_text().endswith("-agent"))

    @unittest.skipIf(os.name=="nt","POSIX executable fixture")
    def test_acp_profile_reaches_the_guest_and_the_candidate(self):
        """`driver: acp` through coding_artifact: the fake engine runs the real guest, which drives the scripted ACP agent."""
        from runner.hermes_coding import CodingError,coding_artifact,validate_profile
        from tests.coding_harnesses import ACP_AGENT,Model
        from tests.mini_swe_agent import base_profile
        from http.server import HTTPServer
        Model.seen=[]
        server=HTTPServer(("127.0.0.1",0),Model);Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        tools=self.dir/"bin";tools.mkdir();work=(self.dir/"work").resolve();(self.dir/"acp_agent.py").write_text(ACP_AGENT)
        profile=validate_profile(dict(base_profile(self.dir,key_env="MODEL_KEY"),agent="goose",driver="acp",
                                              base_url=f"http://127.0.0.1:{server.server_port}/v1"),self.dir)
        # The image's ACP agent: `goose acp` is the scripted agent, pointed at the guest's metered endpoint.
        (tools/"goose").write_text("#!%s\nimport os,sys\nassert sys.argv[1:]==['acp']\nos.environ['FAKE_BASE']=os.environ['OPENAI_BASE_URL']\n"
                                   "exec(open(%r).read())\n"%(sys.executable,str(self.dir/"acp_agent.py")))
        # A container engine that runs each stage on the host: /work is `work`, the agent image pins the ACP versions.
        (tools/"docker").write_text("#!%s\nimport json,os,subprocess,sys\na=sys.argv[1:]\nwork=%r\nrepo=%r\n"
            "if a[0]!='run': sys.exit(0)\nstage=a[a.index('--name')+1].rsplit('-',1)[1];args=a[a.index('--entrypoint')+3:]\n"
            "git=lambda *x: subprocess.run(['git','-C',work,*x],check=True,capture_output=True).stdout\n"
            "if stage=='checkout': subprocess.run(['git','clone','-q',repo,work],check=True)\n"
            "if stage=='agent':\n spec=json.loads(args[-1]);spec['cwd']=work\n"
            " env=dict(os.environ,FLYWHEEL_ACP_PROTOCOL='1',FLYWHEEL_ACP_ADAPTER='goose@1.61.0')\n"
            " sys.exit(subprocess.run([sys.executable,*args[:-1],json.dumps(spec)],env=env).returncode)\n"
            "if stage=='diff': git('add','-A');sys.stdout.buffer.write(git('diff','--cached','--binary','--full-index'))\n"
            "if stage=='rubric': print(json.dumps({'items':[{'id':'scope','passed':True,'reason':'all paths in scope'},{'id':'citations','passed':True,'reason':'no unknown numbers'},{'id':'size','passed':True,'reason':'within limit'}],'passed':True}));sys.exit(0)\n"
            "if stage=='verify': print('verifier ok')\n"%(sys.executable,str(work),str(profile["checkout"])))
        for tool in ("goose","docker"): (tools/tool).chmod(0o755)
        job=dict(instruction="Fix it",brief="b",feedback="",previous=None);metrics={}
        with patch.dict(os.environ,PATH=str(tools)+os.pathsep+os.environ["PATH"],MODEL_KEY="sk-test"):
            artifact=coding_artifact(profile,job,self.worker,metrics)
        self.assertTrue(artifact["tests_passed"]);self.assertIn("goose (ACP) patch",artifact["label"])
        with db(self.path) as c:
            candidate=json.loads(c.execute("SELECT candidate FROM coding_attempts WHERE run=?",(self.rid,)).fetchone()[0])
        self.assertIn("-before\n+after\n",candidate["patch"])
        self.assertEqual(candidate["digest"],hashlib.sha256(candidate["patch"].encode()).hexdigest())
        self.assertEqual((candidate["passed"],candidate["exit_code"]),(True,0))
        # #180 appends the rubric scores to the verifier output; the check result still leads it.
        self.assertTrue(candidate["output"].startswith("verifier ok"),candidate["output"])
        self.assertIn("- rubric: pass",candidate["output"])
        self.assertEqual(candidate["harness"],dict(agent="goose",driver="acp",acp=dict(
            protocol=1,adapter="goose@1.61.0",agent=dict(name="scripted-acp",version="0.1.0"))))
        acp=metrics["acp"]
        self.assertEqual((metrics["harness"],metrics["exit_code"],metrics["meter"]["requests"]),("goose",0,2))
        self.assertEqual((acp["protocol"],acp["stop_reason"],acp["permissions_allowed"],acp["permissions_denied"]),(1,"end_turn",1,2))
        self.assertTrue(metrics["patch_verified"] and metrics["passed"])
        self.assertTrue(all(auth=="Bearer sk-test" for _,auth,_ in Model.seen))
        self.assertIn("ACP v1: stop end_turn, tool calls 1, permissions allowed 1 / denied 2",artifact["body"])
        self.assertIn("Model calls: 2",artifact["body"])
        # The image has no ACP binary: the step fails and says so.
        (tools/"goose").unlink();shutil.rmtree(work)
        with patch.dict(os.environ,PATH=str(tools)+os.pathsep+os.environ["PATH"],MODEL_KEY="sk-test"):
            with self.assertRaisesRegex(CodingError,"goose \\(ACP\\) did not complete.*'goose' is not installed in the image"):
                coding_artifact(profile,job)

    def test_gateway_uses_real_run_permissions(self):
        from intake.gateway import gateway
        from intake.service import Intake
        coding=CodingConsole(self.path)
        users=[dict(self.owner,token="owner"),dict(self.reviewer,token="reviewer"),
               dict(id="other",role="viewer",token="other")]
        intake=Intake(self.path,{"users":users},{},"")
        server=gateway(0,1,intake,coding)
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        origin=f"http://127.0.0.1:{server.server_port}/api/coding/{self.rid}"
        def call(token,suffix="",body=None):
            request=Request(origin+suffix,headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"},
                            data=json.dumps(body).encode() if body is not None else None)
            with urlopen(request,timeout=5) as res:
                return json.load(res)
        self.assertTrue(call("owner")["can_steer"])
        self.assertFalse(call("reviewer")["can_steer"])
        for token in ("other","unknown"):
            with self.assertRaises(HTTPError) as denied:
                call(token)
            self.assertEqual(denied.exception.code,403)
        self.assertTrue(call("owner","/followup",dict(attempt=1,text="Keep the API"))["queued"])
        self.assertEqual(call("reviewer")["events"][-1]["message"],"Keep the API")
        with self.assertRaises(HTTPError) as stale:
            call("owner","/followup",dict(attempt=2,text="stale"))
        self.assertEqual(stale.exception.code,409)

    @unittest.skipUnless(os.environ.get("FLYWHEEL_TEST_CODING_UI"),"requires Chromium and Playwright")
    def test_browser_guidance_steering_and_publication(self):
        from playwright.sync_api import sync_playwright, expect
        from intake.gateway import gateway
        from intake.service import Intake
        coding=CodingConsole(self.path)
        tokens=dict(developer="editor-test-token",reviewer="review-test-token")
        users=[dict(user,token=tokens[user["id"]]) for user in [self.owner,self.reviewer]]
        intake=Intake(self.path,{"users":users},{},"")
        run_id=self.rid
        class Assets(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                if self.path=="/coding.js":
                    body=(ROOT/"ui/assets/coding.js").read_bytes();mime="text/javascript"
                else:
                    body=("""<html><head></head><body><div id="setup"></div><dialog open><section id="run"></section></dialog>
                      <script type="module">
                      import {mountCoding,mountSetup} from '/coding.js';
                      const api=async(path,data)=>{
                        const res=await fetch('/api/'+path,{method:data?'POST':'GET',headers:{
                          Authorization:'Bearer '+location.hash.slice(1),'Content-Type':'application/json'},
                          body:data?JSON.stringify(data):undefined});
                        const result=await res.json();if(!res.ok)throw Error(result.error);return result;
                      };
                      mountSetup(document.querySelector('#setup'),api);
                      mountCoding(document.querySelector('#run'),{id:'RUN_ID',attempt:1},api,async()=>{});
                      </script></body></html>""").replace('RUN_ID',run_id).encode();mime="text/html"
                self.send_response(200);self.send_header("Content-Type",mime);self.end_headers();self.wfile.write(body)
        backend=ThreadingHTTPServer(("127.0.0.1",0),Assets)
        Thread(target=backend.serve_forever,daemon=True).start()
        server=gateway(0,backend.server_port,intake,coding)
        for srv in (backend,server):
            self.addCleanup(srv.server_close);self.addCleanup(srv.shutdown)
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.environ.get("FLYWHEEL_CHROMIUM"))
            page=browser.new_page()
            addr=f"http://127.0.0.1:{server.server_port}/fixture"
            page.goto(addr+"#"+tokens["developer"])
            page.get_by_text("Check coding setup").click()
            expect(page.get_by_text("Hermes coding profile",exact=False)).to_be_visible()
            box=page.get_by_label("Follow-up for the next Hermes turn")
            box.fill("Keep the existing API")
            page.get_by_role("button",name="Send follow-up").click()
            expect(page.get_by_text("Follow-up received · Keep the existing API",exact=False)).to_be_visible()
            self.prepare();coding.publisher=self.publisher
            page.goto(addr+"#"+tokens["reviewer"]);page.reload()
            expect(page.get_by_role("heading",name="Changes")).to_be_visible()
            page.get_by_role("button",name="Open draft PR").click()
            expect(page.get_by_role("link",name="Open pull request #5")).to_have_attribute("href","https://github.com/acme/example/pull/5")
            self.assertEqual(self.remote.pr_writes,1)
            browser.close()

    def test_setup_with_no_publisher(self):
        service=CodingConsole(self.path)
        self.assertFalse(service.route("GET","/api/coding/setup",{},self.owner)["checks"][0]["ready"])
        with self.assertRaises(PermissionError):
            service.route("GET","/api/coding/setup",{},self.reviewer)


if __name__=="__main__":
    unittest.main()
