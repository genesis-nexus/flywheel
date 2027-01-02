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
        # These tests cover the native Hermes path, so they name the agent: a profile without one now
        # defaults to OpenCode (runner/harnesses.DEFAULT_AGENT) and runs through the metering guest.
        self.profile = dict(agent="hermes", repository="acme/fixture", checkout="repo", revision=self.base,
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

    def fake_engine_run(self, hang, empty=False, summary=None):
        """Drive coding_artifact through a fake container engine. Each stage is named by the
        container name; the agent prints more than the cap, then either exits or hangs."""
        engine = self.root / "engine"
        marker = self.root / "agent-hanging"
        (self.root / "fixture.patch").write_text("" if empty else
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
                          '  [ -n "$FIXTURE_SUMMARY" ] && printf "FW_SESSION_SUMMARY %s\\n" "$FIXTURE_SUMMARY" >&2\n'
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
                   FIXTURE_HANG="1" if hang else "", FIXTURE_SUMMARY=json.dumps(summary) if summary else "")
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
        with closing(sqlite3.connect(self.root / "jobs.sqlite")) as c:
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

    def repair_run(self, passes_on, repair_attempts=None, agent_fails_on=0, check_exit=1, session=None, **fields):
        """Drive coding_artifact through an engine whose check first passes on agent turn `passes_on`."""
        engine, turns = self.root / "repair-engine", self.root / "turns"
        turns.write_text("0")
        contexts = self.root / "contexts"
        contexts.write_text("")
        (self.root / "fixture-rubric.json").write_text(json.dumps({"items": [
            {"id": name, "passed": True, "reason": "fine"} for name in ("scope", "citations", "size")], "passed": True}))
        engine.write_text(f"""#!/bin/sh
[ -n "$FIXTURE_COMMANDS" ] && printf '%s\\n' "$(echo "$@" | tr '\\n' ' ')" >>"$FIXTURE_COMMANDS"
case "$1" in volume|rm) exit 0;; esac
prev=
for a in "$@"; do [ "$prev" = --name ] && stage="${{a##*-}}"; prev="$a"; done
n=$(cat "{turns}")
case "$stage" in
 agent) n=$((n+1)); echo $n >"{turns}"; cat >>"{contexts}"; echo >>"{contexts}"; [ $n -ne {agent_fails_on} ];;
 diff) printf 'diff --git a/value b/value\\n--- a/value\\n+++ b/value\\n@@ -1 +1 @@\\n-before\\n+turn %s\\n' $n;;
 verify) [ $n -ge {passes_on} ] && echo checked && exit 0
  echo "FAIL: test_value on turn $n token=supersecretvalue"; exit {check_exit};;
 rubric) cat "{self.root / 'fixture-rubric.json'}";;
esac
""")
        engine.chmod(0o755)
        if repair_attempts is not None:
            fields["repair_attempts"] = repair_attempts
        self.path.write_text(json.dumps(dict(self.profile, **fields)))
        profile, metrics = dict(load_profile(self.path), container_engine=str(engine)), {}
        artifact = coding_artifact(profile, dict(self.job, lease_id=str(uuid.uuid4())), session, metrics)
        return artifact, metrics, [json.loads(line) for line in contexts.read_text().splitlines() if line]

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_a_failed_check_goes_back_to_the_agent_once_and_the_repaired_patch_is_rechecked(self):
        commands = self.root / "commands"
        with patch.dict(os.environ, FIXTURE_COMMANDS=str(commands)):
            artifact, metrics, contexts = self.repair_run(passes_on=2)
        # Only the offline verify stage may run programs it wrote to /tmp.
        mounts = [(line.split()[line.split().index("--name") + 1].rsplit("-", 1)[1], "/tmp:rw,exec," in line)
                  for line in commands.read_text().splitlines() if " --name " in line]
        self.assertEqual({stage for stage, executable in mounts if executable}, {"verify"})
        self.assertTrue(artifact["tests_passed"], artifact["body"])
        self.assertIn("+turn 2", artifact["body"])
        self.assertIn("Repair turns: 1\n", artifact["body"])
        self.assertEqual(metrics["repairs"], 1)
        self.assertEqual([p["phase"] for p in metrics["phases"]],
                         ["admit", "setup", "agent", "patch", "verify", "agent", "patch", "verify", "publish"])
        self.assertEqual(contexts[0]["followups"], [])
        note, = contexts[1]["followups"]
        self.assertIn("Repair turn 1 of 1", note)
        self.assertIn("FAIL: test_value on turn 1", note)
        self.assertNotIn("supersecretvalue", note)

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_repairs_stop_at_the_limit_and_the_run_still_fails(self):
        for limit, turns in ((0, 1), (1, 2), (2, 3)):
            with self.subTest(limit):
                artifact, metrics, contexts = self.repair_run(passes_on=99, repair_attempts=limit)
                self.assertFalse(artifact["tests_passed"])
                self.assertEqual((len(contexts), metrics["repairs"]), (turns, limit))
                self.assertIn(f"FAIL: test_value on turn {turns}", artifact["body"])

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_a_check_that_cannot_run_or_a_short_budget_gets_no_repair_turn(self):
        for name, fields in (("missing check", dict(check_exit=127)), ("no time", dict(agent_seconds=300))):
            with self.subTest(name):
                artifact, metrics, contexts = self.repair_run(passes_on=99, **fields)
                self.assertFalse(artifact["tests_passed"])
                self.assertEqual((len(contexts), metrics["repairs"]), (1, 0))

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_a_broken_repair_turn_keeps_the_first_verdict(self):
        artifact, _, contexts = self.repair_run(passes_on=2, agent_fails_on=2)
        self.assertFalse(artifact["tests_passed"])
        self.assertEqual(len(contexts), 2)
        self.assertIn("+turn 1", artifact["body"])
        self.assertIn("the last did not finish: Hermes did not complete the coding step", artifact["body"])
        self.assertIn("FAIL: test_value on turn 1", artifact["body"])

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_a_repair_is_recorded_on_the_real_session_and_its_candidate(self):
        from runner.sessions import WorkerSession, initialize
        hub, rid = self.root / "hub.sqlite", str(uuid.uuid4())
        with db(hub) as c:
            c.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, snapshot TEXT NOT NULL)")
            now = int(time.time())
            c.execute("INSERT INTO runs VALUES(?,?)", (rid, json.dumps(dict(
                status="running", attempt=1, template_id="hermes-coding", workflow=dict(max_attempts=3),
                lease=dict(id="claim", claimed_at=now, expires_at=now + 120, renew_until=now + 2700)))))
        initialize(hub)
        session = WorkerSession(hub, dict(run_id=rid, attempt=1, lease_id="claim"))
        artifact, *_ = self.repair_run(passes_on=2, session=session)
        self.assertTrue(artifact["tests_passed"], artifact["body"])
        with db(hub, write=False) as c:
            row = c.execute("SELECT phase,candidate FROM coding_attempts").fetchone()
            events = [r["message"] for r in c.execute("SELECT message FROM coding_events ORDER BY id")]
        self.assertEqual((row["phase"], json.loads(row["candidate"])["repairs"]), ("finished", 1))
        self.assertTrue(any("Repair turn 1 of 1" in e and "FAIL: test_value on turn 1" in e for e in events), events)
        self.assertEqual(events[-1], "Independent check passed")

    def test_review_seconds_is_bounded(self):
        self.assertEqual(load_profile(self.path)["review_seconds"], 300)
        for value in (54, 901, True, "300", None):
            self.path.write_text(json.dumps(dict(self.profile, review_seconds=value)))
            with self.subTest(value), self.assertRaisesRegex(CodingError, "review_seconds"):
                load_profile(self.path)

    def test_repair_attempts_is_bounded(self):
        self.assertEqual(load_profile(self.path)["repair_attempts"], 1)
        for value in (-1, 3, True, "1", None):
            self.path.write_text(json.dumps(dict(self.profile, repair_attempts=value)))
            with self.subTest(value), self.assertRaisesRegex(CodingError, "repair_attempts"):
                load_profile(self.path)

    def test_a_patch_only_pass_says_the_tests_were_not_run(self):
        artifact, *_ = self.repair_run(passes_on=1, verification="patch")
        self.assertIn("- patch check: pass", artifact["body"])
        self.assertIn("Project tests were not run.", artifact["body"])
        self.assertNotIn("- tests: pass", artifact["body"])

    def test_a_patch_only_run_does_not_report_that_the_tests_passed(self):
        # The body text is not what publishing reads: the artifact flag is.
        artifact, metrics, _ = self.repair_run(passes_on=1, verification="patch")
        self.assertFalse(artifact["tests_passed"], artifact)
        self.assertTrue(artifact["patch_verified"], artifact)
        self.assertFalse(metrics["tests_passed"], metrics)
        tested, *_ = self.repair_run(passes_on=1)
        self.assertTrue(tested["tests_passed"], tested)
        self.assertFalse(tested.get("patch_verified"), tested)

    def export_summary(self, rows, db=True):
        """Run the exact collector the container runs, against a throwaway HERMES_HOME."""
        from runner.hermes_coding import _SESSION_SUMMARY, _drain_session_summary
        import io
        home = self.root / "hermes-home"
        home.mkdir(exist_ok=True)
        if db is True:
            with closing(sqlite3.connect(home / "state.db")) as state, state:
                state.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, role, content, tool_calls)")
                state.executemany("INSERT INTO messages(role,content,tool_calls) VALUES (?,?,?)", rows)
        elif db:
            (home / "state.db").write_bytes(db)
        result = subprocess.run([sys.executable, "-I", "-c", _SESSION_SUMMARY],
                                env=dict(os.environ, HERMES_HOME=str(home)), capture_output=True)
        summary = {}
        _drain_session_summary(io.BytesIO(result.stdout), subprocess.DEVNULL, summary)
        return result, summary

    @staticmethod
    def tool_call(name, **args):
        return json.dumps([dict(function=dict(name=name, arguments=json.dumps(args)))])

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_an_empty_diff_keeps_the_agents_conclusion_in_the_candidate(self):
        from runner.hermes_coding import EmptyDiff
        summary = dict(message="The value is already `after`; nothing to change.", reads=["read_file: value"])
        wrapped, session, metrics, jobs, key, job = self.fake_engine_run(hang=False, empty=True, summary=summary)
        # CodingJobs re-raises a plain CodingError from the original; the original keeps its type.
        error = wrapped.__cause__
        self.assertIsInstance(error, EmptyDiff)
        reason = str(error)
        self.assertEqual(str(wrapped), reason)
        self.assertIn("exited successfully but produced an empty Git diff", reason)
        self.assertIn("Last assistant message: The value is already `after`; nothing to change.", reason)
        self.assertIn("Files opened or searched (in order): read_file: value", reason)
        candidate = error.candidate
        self.assertEqual((candidate["error"], candidate["output"], candidate["body"]), (reason, reason, reason))
        self.assertEqual((candidate["patch"], candidate["passed"], candidate["base"], candidate["repository"]),
                         ("", False, self.base, "acme/fixture"))
        self.assertEqual(candidate["digest"], hashlib.sha256(b"").hexdigest())
        # The session receives the same candidate and no stdout tail that would duplicate it.
        failed_reason, record = session.failed
        self.assertEqual(failed_reason, reason)
        self.assertEqual(record["candidate"], candidate)
        self.assertEqual(record["last_output"], "")
        self.assertIsNone(session.saved)
        # A replay of the same lease reports the conclusion too, not a bare string.
        with self.assertRaises(CodingError) as replay:
            jobs.execute(key, job, lambda: self.fail("a replay must not run again"))
        self.assertEqual(str(replay.exception), reason)

    def test_the_exported_summary_has_the_last_message_and_ordered_targets(self):
        rows = [("assistant", "first thoughts", self.tool_call("read_file", path="a.py")),
                ("tool", "private tool output", None),
                ("assistant", "second", self.tool_call("search_files", path="src", file_glob="*.py", pattern="needle")),
                ("assistant", "Nothing to change.", self.tool_call("read_file", path="b.py")),
                ("assistant", " \n\t", None)]
        result, summary = self.export_summary(rows)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(summary, dict(message="Nothing to change.", reads=[
            "read_file: a.py", "search_files: src · *.py · needle", "read_file: b.py"]))

    def test_a_huge_conclusion_is_bounded_at_export_and_in_the_failure_reason(self):
        from runner.hermes_coding import OUTPUT_CAP, _empty_diff_reason
        rows = [("assistant", "x" * 100000, self.tool_call("read_file", path="a.py")),
                *[("assistant", None, self.tool_call("read_file", path=f"f{i}.py")) for i in range(40)]]
        _, summary = self.export_summary(rows)
        self.assertEqual(len(summary["message"]), 4096)
        self.assertEqual(len(summary["reads"]), 20)
        self.assertEqual(summary["reads"][:2], ["read_file: a.py", "read_file: f0.py"])
        reason = _empty_diff_reason("Hermes", summary["message"], summary["reads"], {})
        self.assertLessEqual(len(reason.encode()), OUTPUT_CAP)
        self.assertIn("Last assistant message: " + "x" * 100, reason)
        self.assertIn("Files opened or searched (in order): read_file: a.py; read_file: f0.py", reason)
        self.assertEqual(reason.count("\n"), 2)
        wide = _empty_diff_reason("Hermes", "é" * 10000, summary["reads"], {})
        self.assertLessEqual(len(wide.encode()), OUTPUT_CAP)
        self.assertIn("read_file: a.py", wide)

    def test_an_unavailable_state_db_exports_nothing_without_failing(self):
        from runner.hermes_coding import _empty_diff_reason
        cases = {"missing": False, "unreadable": b"this is not a sqlite database" * 20}
        for name, db in cases.items():
            with self.subTest(name):
                result, summary = self.export_summary([], db=db)
                self.assertEqual((result.returncode, result.stdout, summary), (0, b"", {}))
        # A database without the messages table fails the same quiet way.
        (self.root / "hermes-home" / "state.db").unlink()
        with closing(sqlite3.connect(self.root / "hermes-home" / "state.db")) as state, state:
            state.execute("CREATE TABLE unrelated(x)")
        result, summary = self.export_summary([], db=None)
        self.assertEqual((result.returncode, result.stdout, summary), (0, b"", {}))
        reason = _empty_diff_reason("Hermes", None, [], {})
        self.assertIn("Last assistant message: Not available.", reason)
        self.assertIn("Files opened or searched (in order): No targets recorded.", reason)

    @unittest.skipIf(os.name == "nt", "POSIX fake container engine")
    def test_an_empty_diff_without_a_summary_still_fails_as_empty_diff(self):
        from runner.hermes_coding import EmptyDiff
        wrapped, session, *_ = self.fake_engine_run(hang=False, empty=True)
        error = wrapped.__cause__
        self.assertIsInstance(error, EmptyDiff)
        self.assertIn("exited successfully but produced an empty Git diff", str(error))
        # Quiet Hermes prints its final response on stdout; that stands in for the unreadable database.
        self.assertIn("Last assistant message: line ", str(error))
        self.assertLessEqual(len(str(error).encode()), 2000)
        self.assertIn("No targets recorded.", str(error))
        self.assertNotIn("sk-fixturesecret", str(error))
        self.assertEqual(session.failed[1]["candidate"], error.candidate)

    def test_an_empty_diff_is_not_retried_on_another_account_but_a_coding_error_is(self):
        from runner import account_pool, hermes_coding
        from runner.hermes_coding import EmptyDiff, _with_account

        class Pool:
            names = ["one", "two"]
            def __init__(self): self.acquired, self.released = [], []
            def acquire_wait(self, lease, skip, max_wait, probe=None):
                name = next(n for n in self.names if n not in skip)
                self.acquired.append(name)
                return name
            def get(self, name): return dict(needs_login=True, until=0)  # the account is stopped
            def release(self, name, lease): self.released.append(name)
            def summary(self): return "all stopped"

        profile = dict(subscription=dict(accounts=["one", "two"]), agent_seconds=60)
        job = dict(lease_id="lease")

        pool = Pool()
        empty = EmptyDiff("Hermes exited successfully but produced an empty Git diff", "acme/fixture", self.base)
        with patch.object(account_pool, "for_profile", return_value=pool), \
                patch.object(hermes_coding, "_coding_artifact", side_effect=empty) as run:
            with self.assertRaises(EmptyDiff) as raised:
                _with_account(profile, job, None, {})
        self.assertIs(raised.exception, empty)
        self.assertEqual((run.call_count, pool.acquired, pool.released), (1, ["one"], ["one"]))

        pool = Pool()
        ordinary = [CodingError("rate limited"), {"body": "done"}]
        with patch.object(account_pool, "for_profile", return_value=pool), \
                patch.object(hermes_coding, "_coding_artifact", side_effect=ordinary) as run:
            result = _with_account(profile, job, None, {})
        self.assertEqual(result, {"body": "done"})
        self.assertEqual((run.call_count, pool.acquired), (2, ["one", "two"]))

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
