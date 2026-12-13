"""Git evidence round trip and isolated runner integration (Docker on Linux CI)."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from intake.gateway import gateway
from intake.service import Intake
from intake.store import db
from runner.hermes_coding import CHECKOUT, DIFF, VERIFY, VERIFY_PATCH, CodingError, CodingJobs, check_branch_head, coding_artifact, load_profile
from runner.console_service import CodingConsole, DEFAULT_HERMES_IMAGE, DEFAULT_MODEL_NETWORK, WORKER_KEY_ENV


class CodingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()
        git("init", "-q")
        (self.repo / "value").write_text("before\n")
        (self.repo / "legacy").write_text("Existing trailing space \n")
        git("add", "value", "legacy")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
        self.base = git("rev-parse", "HEAD")
        self.tree = git("rev-parse", "HEAD^{tree}")
        self.profile = dict(repository="acme/fixture", checkout="repo", revision=self.base,
                            hermes_image="localhost/flywheel-coding-fixture:test", verifier_image="localhost/flywheel-coding-fixture:test",
                            network="none", model="fixture", base_url="http://model/v1", check="/opt/check")
        self.path = self.root / "profile.json"
        self.path.write_text(json.dumps(self.profile))
        self.job = dict(instruction="Edit value", brief="change it\n\n## Files in scope\n\n- value\n",
                        feedback="", previous=None)

    def test_idempotent_lease_survives_retry_and_reopen(self):
        key = str(uuid.uuid4())
        job = dict(self.job, lease_id=key)
        calls = []
        def run():
            calls.append(1)
            return {"body": "one artifact"}
        path = self.root / "jobs.sqlite"
        jobs = CodingJobs(path)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: jobs.execute(key, job, run), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(CodingJobs(path).execute(key, job, run), results[0])
        with self.assertRaises(CodingError):
            jobs.execute(key, dict(job, brief="different"), run)
        self.assertEqual(len(calls), 1)

    def test_profile_pins_source_and_forbids_host_network(self):
        self.assertEqual(load_profile(self.path)["checkout"], str(self.repo.resolve()))
        for item in (dict(revision="main"), dict(network="host"), dict(check="./check")):
            self.path.write_text(json.dumps(dict(self.profile, **item)))
            with self.assertRaises(CodingError):
                load_profile(self.path)

    def test_local_worker_setup_stages_settings_and_keeps_the_model_key_private(self):
        path = self.root / "hermes-worker.json"
        database = self.root / "hub.sqlite"
        console = CodingConsole(database, profile_file=path)
        developer = {"id":"developer","role":"editor"}
        route = "/api/coding/profile"
        payload = dict(self.profile, checkout=str(self.repo), container_engine="docker",
                       use_key=True, api_key="fixture-worker-key")
        prepare_image = patch.object(CodingConsole,"prepare_hermes_image")
        self.addCleanup(prepare_image.stop)
        prepare_image.start()
        self.assertTrue(console.route("GET",route,{},developer,local=True)["editable"])
        self.assertFalse(console.route("GET",route,{},developer)["editable"])
        with self.assertRaises(PermissionError):
            console.route("POST",route,payload,developer)
        with self.assertRaises(PermissionError):
            console.route("POST",route,payload,{"id":"reviewer","role":"reviewer"},local=True)

        self.assertEqual(console.route("POST",route+"/revision",payload,developer,local=True)["revision"],self.base)
        missing = dict(payload,revision="0"*40)
        info = console.route("POST",route+"/revision",missing,developer,local=True)
        self.assertEqual(info["revision"],self.base)
        self.assertFalse(info["pinned_available"])
        self.assertIn("Use current commit",info["pin_message"])
        self.assertTrue(console.route("POST",route+"/revision",payload,developer,local=True)["pinned_available"])
        with patch.object(CodingConsole,"run_check",return_value=True):
            result = console.route("POST",route+"/check",payload,developer,local=True)
        self.assertTrue(all(check["ready"] for check in result["checks"]))
        self.assertFalse(path.exists())
        with self.assertRaisesRegex(CodingError,"pinned commit"):
            console.route("POST",route,missing,developer,local=True)
        self.assertFalse(path.exists())
        result = console.route("POST",route,dict(missing,revision=info["revision"]),developer,local=True)
        self.assertTrue(result["pending"])
        self.assertFalse(result["active"])
        self.assertTrue(result["has_key"])
        self.assertNotIn(payload["api_key"],json.dumps(result))
        if os.name != "nt":
            self.assertEqual(path.stat().st_mode & 0o777,0o600)

        saved = json.loads(path.read_text())
        self.assertEqual(saved["hermes_image"],DEFAULT_HERMES_IMAGE)
        self.assertNotIn("hermes_image",result["settings"])
        loaded = load_profile(path)
        self.assertEqual(loaded["key_env"],WORKER_KEY_ENV)
        self.assertNotIn("api_key",loaded)
        active = CodingConsole(database,loaded,profile_file=path,active_settings=saved,model_key_available=True)
        self.assertFalse(active.route("GET",route,{},developer,local=True)["pending"])
        self.assertTrue(active.route("POST",route,dict(payload,api_key=""),developer,local=True)["has_key"])
        with self.assertRaisesRegex(CodingError,"Enter an API key"):
            active.route("POST",route,dict(payload,api_key="",base_url="https://new.example.test/v1"),developer,local=True)
        result = active.route("POST",route,dict(payload,use_key=False),developer,local=True)
        self.assertTrue(result["pending"])
        self.assertFalse(result["has_key"])

    def test_quick_setup_detects_git_defaults_and_prepares_the_worker_once(self):
        path = self.root / "hermes-worker.json"
        console = CodingConsole(self.root/"hub.sqlite",profile_file=path)
        developer = {"id":"developer","role":"editor"}
        subprocess.run(["git","-C",str(self.repo),"remote","add","origin","git@github.com:acme/fixture.git"],check=True)
        child = self.repo / "src"
        child.mkdir()
        payload = dict(checkout=str(child), model="test-model", base_url="http://models/v1")
        installed = False
        network_exists = False
        original_run = subprocess.run

        def run(cmd, **kwargs):
            nonlocal installed, network_exists
            if cmd[0] != "podman":
                return original_run(cmd, **kwargs)
            if cmd[1:] == ["pull", DEFAULT_HERMES_IMAGE]:
                installed = True
            if cmd[1:3] == ["network","create"]:
                network_exists = True
            missing_image = cmd[1:] == ["image","inspect",DEFAULT_HERMES_IMAGE] and not installed
            missing_network = cmd[1:] == ["network","inspect",DEFAULT_MODEL_NETWORK] and not network_exists
            return subprocess.CompletedProcess(cmd, int(missing_image or missing_network))

        with patch("runner.console_service.shutil.which",side_effect=lambda name: name if name=="podman" else None), \
                patch("runner.console_service.subprocess.run",side_effect=run) as commands:
            defaults = console.route("GET","/api/coding/profile",{},developer,local=True)["settings"]
            self.assertEqual(defaults,dict(container_engine="podman",network=DEFAULT_MODEL_NETWORK,verification="patch"))
            checks = console.route("POST","/api/coding/profile/check",payload,developer,local=True)["checks"]
            hermes = next(check for check in checks if check["label"]=="Hermes image")
            self.assertFalse(hermes["ready"])
            self.assertIn("when you save",hermes["detail"])
            self.assertEqual({check["label"] for check in checks if check.get("on_save")},
                             {"Hermes image","Built-in patch check","Model network"})
            self.assertFalse(installed)
            self.assertFalse(network_exists)
            self.assertFalse(path.exists())
            for _ in range(2):
                result = console.route("POST","/api/coding/profile",payload,developer,local=True)
                self.assertNotIn("verifier_image",result["settings"])
            pulls = [call.args[0] for call in commands.call_args_list if call.args[0][:2]==["podman","pull"]]
            creates = [call.args[0] for call in commands.call_args_list if call.args[0][:3]==["podman","network","create"]]
        self.assertEqual(pulls,[["podman","pull",DEFAULT_HERMES_IMAGE]])
        self.assertEqual(creates,[["podman","network","create","--driver","bridge",DEFAULT_MODEL_NETWORK]])
        saved = load_profile(path)
        self.assertEqual(saved["hermes_image"],DEFAULT_HERMES_IMAGE)
        self.assertEqual(saved["verifier_image"],DEFAULT_HERMES_IMAGE)
        self.assertEqual(saved["verification"],"patch")
        self.assertEqual(saved["repository"],"acme/fixture")
        self.assertEqual(saved["checkout"],str(self.repo.resolve()))
        self.assertEqual(saved["revision"],self.base)

    def test_a_failed_download_does_not_save_the_worker_profile(self):
        path = self.root / "hermes-worker.json"
        console = CodingConsole(self.root/"hub.sqlite",profile_file=path)
        payload = dict(self.profile, checkout=str(self.repo), container_engine="docker")
        developer = {"id":"developer","role":"editor"}
        inspected = dict(checkout=str(self.repo), repository="acme/fixture", revision=self.base)
        with patch.object(console,"inspect_checkout",return_value=inspected), \
                patch.object(CodingConsole,"run_check",side_effect=[False,True]):
            with patch("runner.console_service.subprocess.run",side_effect=subprocess.CalledProcessError(1,["docker","pull"])):
                with self.assertRaisesRegex(CodingError,"Could not download the Hermes image"):
                    console.route("POST","/api/coding/profile",payload,developer,local=True)
        self.assertFalse(path.exists())

    def test_worker_activity_streams_before_save_finishes_and_preserves_field_errors(self):
        database = self.root / "hub.sqlite"
        with db(database) as connection:
            connection.executescript((ROOT/"db/schema.sql").read_text())
        users = [{"id":"developer","role":"editor","token":"fixture-developer"}]
        intake = Intake(database, {"users":users}, {}, "")
        path = self.root / "hermes-worker.json"
        console = CodingConsole(database, profile_file=path)
        server = gateway(0, 1, intake, console, local_worker_setup=True)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        payload = dict(self.profile, checkout=str(self.repo), use_key=True, api_key="fixture-secret")

        def submit(settings):
            return urlopen(Request(f"http://127.0.0.1:{server.server_port}/api/coding/profile",
                                   json.dumps(settings).encode(), headers={"Content-Type":"application/json",
                                   "Authorization":"Bearer fixture-developer","Accept":"application/x-ndjson"}), timeout=5)

        resume = Event()
        def wait_for_reader(cmd):
            if cmd[1:3] == ["image", "inspect"]:
                return resume.wait(5)
            return True

        with patch.object(console, "run_check", side_effect=wait_for_reader), submit(payload) as response:
            self.assertEqual(response.headers.get_content_type(), "application/x-ndjson")
            while "Hermes image" not in json.loads(response.readline())["activity"]:
                pass
            self.assertFalse(path.exists())
            resume.set()
            remaining = response.read()
            self.assertNotIn(b"fixture-secret", remaining)
            self.assertTrue(json.loads(remaining.splitlines()[-1])["result"]["has_key"])
        with submit(dict(payload, revision="0"*40)) as response:
            last = json.loads(response.readlines()[-1])
            self.assertEqual(last["field"], "checkout")
            self.assertIn("pinned commit", last["error"])

    def test_worker_uses_explicit_commit_when_checkout_head_is_unborn(self):
        path = self.root / "hermes-worker.json"
        console = CodingConsole(self.root/"hub.sqlite",profile_file=path)
        developer = {"id":"developer","role":"editor"}
        subprocess.run(["git","-C",str(self.repo),"remote","add","origin","git@github.com:acme/fixture.git"],check=True)
        subprocess.run(["git","-C",str(self.repo),"symbolic-ref","HEAD","refs/heads/unborn"],check=True)
        route = "/api/coding/profile"
        payload = dict(checkout=str(self.repo), revision=self.base, model="fixture", base_url="http://model/v1")
        with self.assertRaisesRegex(CodingError,"no current commit"):
            console.route("POST",route+"/check",dict(payload,revision=""),developer,local=True)
        with self.assertRaisesRegex(CodingError,"Git working tree"):
            console.route("POST",route+"/check",dict(payload,checkout=str(self.root)),developer,local=True)
        preview = console.route("POST",route+"/revision",payload,developer,local=True)
        self.assertTrue(preview["pinned_available"])
        checks = console.route("POST",route+"/check",payload,developer,local=True)["checks"]
        self.assertTrue(next(check for check in checks if check["label"]=="Pinned Git commit")["ready"])
        with patch.object(console,"prepare_hermes_image"), patch.object(console,"prepare_model_network"):
            console.route("POST",route,payload,developer,local=True)
        self.assertEqual(load_profile(path)["revision"],self.base)

    def test_folder_picker_lists_subfolders_only_in_the_local_console(self):
        database = self.root / "hub.sqlite"
        with db(database) as connection:
            connection.executescript((ROOT/"db/schema.sql").read_text())
        users = [
            {"id":"developer","role":"editor","token":"fixture-developer"},
            {"id":"reviewer","role":"reviewer","token":"fixture-reviewer"},
        ]
        service = Intake(database,{"users":users},{},"")
        local = gateway(0,1,service,local_worker_setup=True)
        central = gateway(0,1,service)
        for server in (local,central):
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        folder = self.root/"folder"
        folder.mkdir()
        (folder/"Source").mkdir()
        (folder/".hidden").mkdir()
        (folder/"private.txt").write_text("private fixture contents")

        def list_folders(server, token, path):
            request = Request(f"http://127.0.0.1:{server.server_port}/api/local/folders",
                              json.dumps({"path":path}).encode(),
                              headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
            with urlopen(request,timeout=5) as response:
                return json.load(response)

        result = list_folders(local,"fixture-developer",str(folder))
        self.assertEqual(result["path"],str(folder.resolve()))
        self.assertEqual(result["parent"],str(self.root.resolve()))
        self.assertEqual(result["folders"],[{"name":"Source","path":str(folder.resolve()/"Source")}])
        for server,token,path,status in [
            (local,"fixture-reviewer",str(folder),403),
            (central,"fixture-developer",str(folder),403),
            (local,"fixture-developer","./folder",400),
            (local,"fixture-developer",str(folder/"private.txt"),400),
        ]:
            with self.subTest(token=token,path=path,status=status):
                with self.assertRaises(HTTPError) as raised:
                    list_folders(server,token,path)
                self.assertEqual(raised.exception.code,status)

    @unittest.skipIf(os.name == "nt", "POSIX helper scripts")
    def test_a_pin_behind_the_branch_head_is_refused_before_dispatch(self):
        git = lambda *a: subprocess.check_output(["git", "-C", str(self.repo), "-c", "user.name=F", "-c",
                                                  "user.email=f@example.invalid", *a], text=True).strip()
        profile = dict(self.profile, checkout=str(self.repo), branch="release")
        check_branch_head(dict(profile, branch=""))  # no branch configured: nothing to compare
        with self.assertRaisesRegex(CodingError, "Could not find branch release"):
            check_branch_head(profile)  # unreadable is an error, not a pass
        git("branch", "release")
        check_branch_head(profile)
        git("checkout", "-q", "release")
        git("commit", "-q", "--allow-empty", "-m", "advance")
        head = git("rev-parse", "HEAD")
        with self.assertRaises(CodingError) as caught:
            check_branch_head(profile)
        self.assertIn(self.base, str(caught.exception))
        self.assertIn(head, str(caught.exception))
        check_branch_head(dict(profile, revision=head))
        with self.assertRaisesRegex(CodingError, "Invalid branch"):
            from runner.hermes_coding import validate_profile
            validate_profile(dict(self.profile, branch="--bad"), self.root)

    def test_patch_reconstruction(self):
        inputs = self.root / "inputs"
        work = self.root / "work"
        work.mkdir()
        inputs.mkdir()
        with (inputs / "base.pack").open("wb") as out:
            subprocess.run(["git", "-C", str(self.repo), "pack-objects", "--revs", "--stdout"],
                           input=self.tree.encode()+b"\n", stdout=out, check=True)
        def helper(script, name, *args, check=True):
            sandbox = self.root / name
            sandbox.mkdir()
            # Run the exact Git commands from the container in separate temp directories.
            script = script.replace("/tmp", str(sandbox)).replace("/inputs", str(inputs)).replace("/work", str(work))
            return subprocess.run(["sh","-c",script,name,self.tree,*args], cwd=work, capture_output=True,check=check)
        helper(CHECKOUT, "checkout")
        (work / "value").write_text("after\n")
        (work / "added").write_text("new\n")
        patch = helper(DIFF, "diff").stdout
        self.assertIn(b"new file mode", patch)
        (inputs / "candidate.patch").write_bytes(patch)
        check = self.root / "check"
        check.write_text('#!/bin/sh\ntest "$(cat value)" = after && test -f added\n')
        check.chmod(0o755)
        self.assertEqual(helper(VERIFY, "verify", str(check)).returncode, 0)
        self.assertNotEqual(helper(VERIFY, "missing", str(self.root / "absent"), check=False).returncode, 0)
        result = helper(VERIFY_PATCH, "patch-check")
        self.assertIn(b"passes Git whitespace and conflict-marker checks", result.stdout)
        (work / "added").write_text("trailing whitespace \n")
        (inputs / "candidate.patch").write_bytes(helper(DIFF, "whitespace-diff").stdout)
        result = helper(VERIFY_PATCH, "whitespace-check", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"trailing whitespace", result.stdout)
        self.assertEqual((self.repo / "value").read_text(), "before\n")

    def fake_engine_run(self, hang):
        """Drive coding_artifact through a fake container engine. Each stage is named by the
        container name; the agent prints more than the cap, then either exits or hangs."""
        engine = self.root / "engine"
        marker = self.root / "agent-hanging"
        (self.root / "fixture.patch").write_text(
            "diff --git a/value b/value\n--- a/value\n+++ b/value\n@@ -1 +1 @@\n-before\n+after\n")
        (self.root / "fixture-rubric.json").write_text(json.dumps({"items": [
            {"id": "scope", "passed": True, "reason": "all paths in scope"},
            {"id": "citations", "passed": True, "reason": "no unknown numbers"},
            {"id": "size", "passed": True, "reason": "within limit"}], "passed": True}))
        engine.write_text('#!/bin/sh\ncase "$1" in volume|rm) exit 0;; esac\nprev=\n'
                          'for a in "$@"; do [ "$prev" = --name ] && stage="${a##*-}"; prev="$a"; done\n'
                          'case "$stage" in\n'
                          ' agent) cat >/dev/null; i=0\n'
                          '  while [ $i -lt 300 ]; do printf "working line %03d\\n" $i; i=$((i+1)); done\n'
                          '  printf "OPENAI_API_KEY=sk-fixturesecretvalue123456\\nlast words before the hang\\n"\n'
                          '  if [ -n "$FIXTURE_HANG" ]; then touch "$FIXTURE_MARKER"; exec sleep 30; fi;;\n'
                          ' diff) cat "$FIXTURE_PATCH";;\n verify) echo checked;;\n rubric) cat "$FIXTURE_RUBRIC";;\nesac\n')
        engine.chmod(0o755)
        profile = dict(load_profile(self.path), container_engine=str(engine))

        class Session:
            saved = failed = None
            def check(self): pass
            def turn(self): return [], 0
            def freeze(self, through): return True
            def save(self, candidate, body):
                self.saved = candidate
                return "proof"
            def fail(self, reason, record): self.failed = (reason, record)

        # Once the agent hangs, each monotonic reading jumps 400 s so the real 600 s limit fires in seconds.
        from runner import hermes_coding
        import time as real
        jump = [0.0]
        def monotonic():
            if marker.exists():
                jump[0] += 400
            return real.monotonic() + jump[0]
        clock = type("Clock", (), dict(time=staticmethod(real.time), sleep=staticmethod(real.sleep),
                                       monotonic=staticmethod(monotonic)))
        session, metrics, key = Session(), {}, str(uuid.uuid4())
        job = dict(self.job, lease_id=key)
        jobs = CodingJobs(self.root / "jobs.sqlite")
        env = dict(FIXTURE_MARKER=str(marker), FIXTURE_PATCH=str(self.root / "fixture.patch"),
                   FIXTURE_RUBRIC=str(self.root / "fixture-rubric.json"),
                   FIXTURE_HANG="1" if hang else "")
        with patch.dict(os.environ, env), patch.object(hermes_coding, "time", clock):
            try:
                result = jobs.execute(key, job, lambda: coding_artifact(profile, job, session, metrics))
            except CodingError as exc:
                result = exc
        return result, session, metrics, jobs, key, job

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_a_hanging_agent_leaves_its_open_phase_and_capped_last_output(self):
        error, session, metrics, jobs, key, job = self.fake_engine_run(hang=True)
        self.assertIsInstance(error, CodingError)
        self.assertEqual(str(error), "agent timed out")
        phases = metrics["phases"]
        self.assertEqual([p["phase"] for p in phases], ["admit", "setup", "agent"])
        self.assertTrue(all(p["ended"] >= p["started"] for p in phases[:2]))
        self.assertIn("started", phases[-1])
        self.assertNotIn("ended", phases[-1])
        last = metrics["last_output"]
        self.assertEqual(len(last), 2000)
        self.assertTrue(last.endswith("last words before the hang\n"))
        self.assertIn("working line 299", last)
        self.assertNotIn("sk-fixturesecret", last)
        self.assertIn("OPENAI_API_KEY=[redacted]", last)
        # The run record reaches the session and the lease's receipt error field.
        reason, record = session.failed
        self.assertEqual((reason, record), ("agent timed out", dict(phases=phases, last_output=last)))
        self.assertIsNone(session.saved)
        import sqlite3
        with sqlite3.connect(self.root / "jobs.sqlite") as c:
            stored = c.execute("SELECT error FROM coding_jobs WHERE lease=?", (key,)).fetchone()[0]
        reason, _, record = stored.partition("\n\nRun record: ")
        self.assertEqual((reason, json.loads(record)), ("agent timed out", dict(phases=phases, last_output=last)))
        with self.assertRaisesRegex(CodingError, r"^agent timed out$"):
            jobs.execute(key, job, lambda: self.fail("a replay must not run again"))

        # The real session writes one phase event, which the run activity timeline already shows.
        from runner.sessions import WorkerSession, initialize
        hub = self.root / "hub.sqlite"
        initialize(hub)
        worker = WorkerSession.__new__(WorkerSession)
        worker.path, worker.rid, worker.attempt = hub, "run-1", 1
        worker.fail("agent timed out", dict(phases=phases, last_output=last))
        with db(hub) as c:
            rows = c.execute("SELECT kind,message FROM coding_events WHERE run='run-1' AND attempt=1").fetchall()
        self.assertEqual([r[0] for r in rows], ["phase"])
        self.assertTrue(rows[0][1].startswith("Stopped during agent: agent timed out\nLast output:\n"))
        self.assertTrue(rows[0][1].endswith(last))

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_a_passing_run_records_every_phase_with_start_and_end(self):
        artifact, session, metrics, *_ = self.fake_engine_run(hang=False)
        self.assertTrue(artifact["tests_passed"], artifact)
        names = ["admit", "setup", "agent", "patch", "verify", "publish"]
        self.assertEqual([p["phase"] for p in metrics["phases"]], names)
        for p in metrics["phases"]:
            self.assertGreaterEqual(p["ended"], p["started"])
        self.assertEqual(session.saved["phases"], metrics["phases"])
        self.assertNotIn("last_output", session.saved)
        self.assertNotIn("last_output", metrics)
        self.assertIsNone(session.failed)

    @unittest.skipUnless(os.getenv("FLYWHEEL_TEST_CODING_DOCKER"), "requires a Linux Docker daemon")
    def test_docker_receipts(self):
        # The CLI fixture substitutes only the model-driven edit. Docker, checkout,
        # patch capture and the separate independent verification command are real.
        context = self.root / "image"
        context.mkdir()
        (context/"hermes").write_text(
            '#!/bin/sh\nset -eu\ntest "$(id -u)" = 65532\ntest "$1" = chat\n'
            'test "$HERMES_WRITE_SAFE_ROOT" = /work\ntest "$PWD" = "$HERMES_WRITE_SAFE_ROOT"\n'
            'test ! -e /inputs/base.pack\ncat >/dev/null\nv=$(cat value)\ncase "$v" in old) echo new;; before) echo after;; *) exit 1;; esac > value\n')
        (context/"check").write_text('#!/bin/sh\nset -eu\ntest -z "${OPENAI_API_KEY:-}"\n'
                                    'case "$(cat value)" in after|new) echo checked;; *) exit 1;; esac\n')
        (context/"Dockerfile").write_text("FROM docker.io/library/alpine:3.22\nRUN apk add --no-cache git python3\n"
                                          "COPY hermes /usr/local/bin/hermes\nCOPY check /opt/check\n"
                                          "RUN chmod 755 /opt/check /usr/local/bin/hermes\n")
        engine = os.getenv("FLYWHEEL_TEST_ENGINE","docker")
        subprocess.run([engine,"build","-q","-t",self.profile["hermes_image"],str(context)],check=True)
        profile = dict(load_profile(self.path),container_engine=engine)
        passed = coding_artifact(profile, self.job)
        patch = passed["body"].split("\n\nPatch:\n", 1)[1].encode()
        self.assertIn(hashlib.sha256(patch).hexdigest(), passed["body"])
        self.assertIn("checked", passed["body"])
        self.assertTrue(passed["tests_passed"])
        missing = coding_artifact(dict(profile,check="/opt/missing"),self.job)
        self.assertFalse(missing["tests_passed"])
        self.assertIn("exit 127",missing["body"])
        self.assertEqual((self.repo/"value").read_text(),"before\n")


class AdapterTimeoutTests(unittest.TestCase):
    """The hub waits longer than the step it is waiting on, or a live run reads as a dead one."""

    def test_the_timeout_follows_the_profile_budget(self):
        from runner.hermes_coding import adapter_timeout
        self.assertEqual(adapter_timeout({"agent_seconds": 2700, "job_seconds": 3300}), 3420)

    def test_a_small_profile_keeps_a_usable_floor(self):
        from runner.hermes_coding import adapter_timeout
        self.assertEqual(adapter_timeout({"agent_seconds": 60, "job_seconds": 90}), 210)

    def test_an_unusable_budget_is_treated_as_unset(self):
        from runner.hermes_coding import adapter_timeout
        self.assertEqual(adapter_timeout({"agent_seconds": 0, "job_seconds": 0}), 3420)
        self.assertEqual(adapter_timeout({"agent_seconds": -5}), 3420)
        self.assertEqual(adapter_timeout({"agent_seconds": "2700"}), 3420)
        self.assertEqual(adapter_timeout({"agent_seconds": 1200, "job_seconds": 0}), 1920)

    def test_the_hub_wall_outlasts_the_step_budget(self):
        from runner.hermes_coding import adapter_timeout
        for job in (90, 3300, 43200):
            self.assertEqual(adapter_timeout({"agent_seconds": 60, "job_seconds": job}), job + 120)

    def test_a_missing_job_budget_falls_back_to_the_agent_budget(self):
        from runner.hermes_coding import adapter_timeout
        self.assertEqual(adapter_timeout({"agent_seconds": 1200}), 1920)
        self.assertEqual(adapter_timeout({}), 3420)

    def test_an_absurd_budget_is_clamped(self):
        from runner.hermes_coding import adapter_timeout
        self.assertEqual(adapter_timeout({"job_seconds": 10**9}), 46800)

    def test_a_replay_waits_the_configured_length_not_the_old_wall(self):
        from runner.hermes_coding import CodingJobs, CodingError
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.sqlite"
            key = hashlib.sha256(b"lease").hexdigest()
            job = {"lease_id": key, "instruction": "one"}
            started = int(time.time()) - 2000
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE coding_jobs (lease TEXT PRIMARY KEY, request TEXT NOT NULL, "
                           "started INTEGER NOT NULL, receipt TEXT, error TEXT)")
                db.execute("INSERT INTO coding_jobs (lease,request,started) VALUES (?,?,?)",
                           (key, hashlib.sha256(json.dumps(job, sort_keys=True).encode()).hexdigest(), started))
            with self.assertRaises(CodingError):
                CodingJobs(path).execute(key, job, lambda: {})
            with patch("runner.hermes_coding.time.sleep", side_effect=AssertionError("still waiting")):
                with self.assertRaises(AssertionError):
                    CodingJobs(path, unresolved_after=3600).execute(key, job, lambda: {})


if __name__ == "__main__":
    unittest.main()
