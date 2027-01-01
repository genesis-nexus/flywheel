"""Black-box test of the built binary. No dependency beyond Python's standard library."""

import concurrent.futures
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
BIN = Path(
    sys.argv[1]
    if len(sys.argv) > 1
    else ROOT / "target/debug" / ("flywheel.exe" if os.name == "nt" else "flywheel")
).resolve()


def port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def stop(p):
    """Stop a launched process and the children it started.

    On Windows a terminate() reaches only the parent, and dev.py starts the runtimes
    itself: the grandchildren keep the inherited stdout pipe open, so waiting for the
    pipe afterwards blocks for as long as they live. taskkill /T takes the tree.
    """
    if sys.platform == "win32":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)],
                       capture_output=True, timeout=30)
    else:
        p.send_signal(signal.SIGINT)


def stage(name):
    """Name the section being exercised, so a hang says where it happened."""
    print("smoke:", name, flush=True)


def wait(fn):
    for _ in range(120):
        try:
            result = fn()
            if result:
                return result
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError("Timed out waiting for service state")


def api(base, path, token, body=None, status=200):
    req = Request(
        base + path,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + token,
        },
    )
    try:
        with urlopen(req, timeout=5) as res:
            assert res.status == status, (res.status, status)
            return json.load(res)
    except HTTPError as error:
        assert error.code == status, (path, error.code, error.read().decode())
        return None


class Model(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"] == "Bearer fixture-secret"
        assert self.headers["Idempotency-Key"]
        if self.path == "/hermes/v1/chat/completions":
            assert payload["model"] == "hermes-agent"
            instruction = payload["messages"][0]["content"]
            body = {"choices": [{"message": {"content": "Hermes test runtime\\n" + instruction}}]}
        elif self.path == "/coding":
            brief = payload["job"]["brief"]
            artifact = {"label": "Independent check", "body": brief, "url": None}
            if brief != "omit result":
                artifact["tests_passed"] = brief == "good patch"
            body = {"artifact": artifact}
        elif self.path in ("/pi", "/opencode"):
            runtime = self.path[1:]
            job = payload["job"]
            assert payload["protocol"] == "flywheel.agent.v1" and job["adapter"] == runtime
            assert "lease_id" not in job and "run_id" not in job
            body = {"artifact": {"label": runtime + " runtime evidence", "body": job["instruction"], "url": None}}
        elif self.path == "/v1/chat/completions":
            assert (
                payload["model"] == "test-model"
                and payload["messages"][1]["role"] == "user"
            )
            body = {
                "choices": [
                    {
                        "message": {
                            "content": "Objective and evidence. "
                            + "Test evidence for reviewer. " * 5
                        }
                    }
                ]
            }
        else:
            assert self.path == "/agent" and payload["protocol"] == "flywheel.agent.v1"
            body = {
                "artifact": {
                    "label": "Fixture pull request",
                    "body": "Objective and evidence. "
                    + "Mock change set verified. " * 5,
                    "url": "https://github.com/example/widgets/pull/7",
                }
            }
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def check_cli_shims():
    import importlib.util
    from unittest.mock import patch

    spec = importlib.util.spec_from_file_location("flywheel_shim", ROOT / "examples/shim.py")
    shim = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shim)
    job = dict(instruction="Pinned instruction", brief="Review inventory", feedback="Include evidence", previous=None)
    for runtime in ("hermes", "pi", "opencode"):
        with patch.object(shim.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, stdout="CLI evidence")) as run:
            result = shim.cli_artifact(runtime, job)
            assert result["body"] == "CLI evidence"
            args, kwargs = run.call_args
            assert args[0][0] == runtime and json.loads(kwargs["input"]) == job
            assert kwargs["check"] and kwargs["timeout"] == 60
            if runtime == "hermes":
                assert args[0] == ["hermes", "chat", "--quiet", "--query-file", "-"]
                shim.cli_artifact(runtime, job, "local-model")
                assert run.call_args.args[0][-2:] == ["--model", "local-model"]
                assert "--model" not in shim.CLI_COMMANDS["hermes"]

    spec = importlib.util.spec_from_file_location("flywheel_dev", ROOT / "scripts/dev.py")
    dev = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dev)
    with patch.dict(os.environ, {}, clear=True):
        assert dev.resolve_hermes(["hermes"], None, None, {}) == "cli"
        assert dev.resolve_hermes(["hermes"], None, None, {"hermes": {"type": "openai"}}) == "registry"
        try:
            dev.resolve_hermes(["hermes"], "gateway", None, {})
        except ValueError as error:
            assert "HERMES_API_SERVER_KEY" in str(error)
        else:
            raise AssertionError("Default gateway requires a configured credential")
        os.environ["HERMES_API_SERVER_KEY"] = "fixture"
        assert dev.resolve_hermes(["hermes"], None, None, {}) == "gateway"
        assert dev.resolve_hermes(["hermes"], "cli", None, {}) == "cli"
        assert dev.resolve_hermes(["hermes"], None, "local-model", {}) == "cli"


def check_clean_launch():
    """A clean start prints no runtime queue errors: the runtimes wait for the hub."""
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "repo"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns(".git", "target", ".flywheel", "node_modules", "__pycache__"))
        p = subprocess.Popen(
            [sys.executable, str(copy / "scripts/dev.py"), "--bin", str(BIN), "--hub-port", str(port()),
             "--local-port", str(port()), "--adapter-port", str(port())],
            cwd=copy, env=dict(os.environ, HOME=temp), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            # A launch that never prints its prompt must fail with what it did print,
            # not hang the job: a plain readline() blocks forever on a platform where
            # the child dies before the banner.
            lines, seen = [], threading.Event()

            def read():
                for line in p.stdout:
                    lines.append(line)
                    if "Ctrl+C" in line:
                        seen.set()
                seen.set()

            threading.Thread(target=read, daemon=True).start()
            if not seen.wait(timeout=120):
                raise AssertionError("the console never printed its Ctrl+C prompt: " + "".join(lines))
            time.sleep(1)
        finally:
            # Ctrl+C to a child is a POSIX capability; Windows raises "Unsupported signal: 2"
            # for it, so the whole process tree is stopped there instead.
            stop(p)
            try:
                tail = p.communicate(timeout=15)[0]
            except subprocess.TimeoutExpired:
                p.kill()
                try:
                    tail = p.communicate(timeout=15)[0]
                except subprocess.TimeoutExpired:
                    tail = ""  # a surviving grandchild still holds the pipe
        output = "".join(lines) + tail
        assert "could not reach its queue" not in output, output


def main():
    stage("cli shims")
    check_cli_shims()
    stage("clean launch")
    check_clean_launch()
    stage("hub workflow")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        hub_port = port()
        local_port = port()
        hub = f"http://127.0.0.1:{hub_port}"
        local = f"http://127.0.0.1:{local_port}"
        tokens = {
            k: secrets.token_urlsafe(32)
            for k in (
                "editor",
                "reviewer",
                "viewer",
                "stranger",
                "worker",
                "cloud",
                "central",
                "other-worker",
                "admin-worker",
                "admin",
            )
        }
        fake = ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=fake.serve_forever, daemon=True).start()
        origin = f"http://127.0.0.1:{fake.server_port}"
        adapters = {
            "demo": {"type": "demo"},
            "model": {
                "type": "openai",
                "endpoint": origin + "/v1",
                "model": "test-model",
                "key_env": "TEST_MODEL_KEY",
                "charge_cents": 3,
            },
            "custom": {
                "type": "http",
                "endpoint": origin + "/agent",
                "key_env": "TEST_MODEL_KEY",
                "charge_cents": 3,
            },
        }
        adapters["hermes"] = dict(adapters["model"], endpoint=origin + "/hermes/v1", model="hermes-agent", charge_cents=0)
        adapters["hermes-coding"] = dict(adapters["custom"], type="hermes_coding",
                                        endpoint=origin + "/coding", charge_cents=0)
        for runtime in ("pi", "opencode"):
            adapters[runtime] = dict(adapters["custom"], endpoint=origin + "/" + runtime, charge_cents=0)
        sandbox = json.loads((ROOT / "runtime/adapters.json").read_text())["sandbox-model"]
        adapters["sandbox-model"] = dict(sandbox, module=str(ROOT/"runtime/text-agent.wasm"),
                                          endpoint=origin+"/v1", model="test-model",
                                          key_env="TEST_MODEL_KEY", charge_cents=0)
        # A valid module with an unbounded prepare phase exercises the supervisor's wall deadline.
        spin = root / "spin.wasm"
        reference = (ROOT / "runtime/text-agent.wasm").read_bytes()
        straight = bytes.fromhex("0a0b02040020000b040020000b")
        forever = bytes.fromhex("0a1002090003400c000b20000b040020000b")
        assert reference.endswith(straight)
        spin.write_bytes(reference[:-len(straight)] + forever)
        adapters["deadline"] = dict(adapters["sandbox-model"], module=str(spin),
                                    sha256=hashlib.sha256(spin.read_bytes()).hexdigest())
        users = [
            {"id": k, "role": role, "token": tokens[k], "budget_cents": 7}
            for k, role in [
                ("editor", "editor"),
                ("reviewer", "reviewer"),
                ("viewer", "viewer"),
                ("stranger", "editor"),
                ("admin", "admin"),
            ]
        ]
        users[0].update(worker_token=tokens["worker"], cloud_token=tokens["cloud"], central_token=tokens["central"])
        users[0]["max_active_steps"] = 1
        users[3]["central_token"] = tokens["other-worker"]
        users[2]["read_owners"] = ["editor"]
        users[4].update(budget_cents=100, central_token=tokens["admin-worker"])
        (root / "config.json").write_text(
            json.dumps({"users": users, "adapters": adapters})
        )
        (root / "registry.json").write_text(json.dumps(adapters))
        env = dict(
            os.environ,
            FLYWHEEL_CONFIG=str(root / "config.json"),
            FLYWHEEL_DB=str(root / "db"),
            FLYWHEEL_CENTRAL_URL=hub,
            FLYWHEEL_LOCAL_ADAPTERS=str(root / "registry.json"),
            TEST_MODEL_KEY="fixture-secret",
            FLYWHEEL_NODE=shutil.which("node") or "node",
        )
        procs = []

        def start(mode, **overrides):
            p = subprocess.Popen(
                [str(BIN), mode],
                env=dict(env, **overrides),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            procs.append(p)
            return p

        def get(r):
            return api(hub, "/api/runs/" + r["id"], tokens["editor"])

        def at(r, s):
            def check():
                value = get(r)
                if value["status"] in ("failed", "budget_blocked") and value["status"] != s:
                    raise AssertionError((value["workflow"]["steps"][0]["adapter"], value["events"][-1]["message"]))
                return value if value["status"] == s else None

            return wait(check)

        def launch(template, target="central"):
            return api(
                local,
                "/api/runs",
                tokens["editor"],
                {
                    "template_id": template,
                    "target": target,
                    "reviewer": "reviewer",
                    "brief": "Prepare acceptance evidence",
                },
            )

        def review(r, decision, note="", base=hub, status=200):
            return api(
                base,
                "/api/runs/" + r["id"] + "/decision",
                tokens["reviewer"],
                dict(
                    attempt=r["attempt"],
                    cursor=r["cursor"],
                    decision=decision,
                    note=note,
                ),
                status,
            )

        try:
            central = start("hub", FLYWHEEL_BIND=f"127.0.0.1:{hub_port}")
            start(
                "local",
                FLYWHEEL_BIND=f"127.0.0.1:{local_port}",
            )
            wait(lambda: api(local, "/mode", ""))
            wait(lambda: api(hub, "/mode", ""))
            api(hub, "/api/state", "invalid", status=401)
            api(hub, "/api/worker/claim", tokens["editor"], {"adapters": ["demo"]}, 401)
            queued = launch("delivery")
            sibling = launch("delivery", "local")
            cap = {"adapters": ["demo"], "run_id": queued["id"]}
            assert api(hub, "/api/worker/demand", tokens["other-worker"]) == []
            assert api(hub, "/api/worker/claim", tokens["other-worker"], cap) is None
            lease = api(hub, "/api/worker/claim", tokens["central"], cap)
            assert lease["run_id"] == queued["id"]
            assert api(hub, "/api/worker/demand", tokens["worker"]) == []
            assert api(hub, "/api/worker/claim", tokens["worker"], dict(cap, run_id=sibling["id"])) is None
            progress_path = "/api/worker/" + queued["id"] + "/progress"
            update = {"lease_id":lease["lease_id"],"phase":"preparing_example"}
            api(hub, progress_path, tokens["central"], dict(update,lease_id="stale"), 409)
            api(hub, progress_path, tokens["other-worker"], update, 404)
            for _ in range(2):
                api(hub, progress_path, tokens["central"], update)
            events = [e for e in get(queued)["events"] if e.get("phase")]
            assert [(e["phase"],e["attempt"],e["step"]) for e in events] == [("preparing_example",1,0)]
            receipt = {"lease_id": lease["lease_id"], "result": {"Err": "Fixture finished"}}
            path = "/api/worker/" + queued["id"] + "/finish"
            api(hub, path, tokens["other-worker"], receipt, 404)
            api(hub, path, tokens["central"], receipt)
            start("runtime", FLYWHEEL_WORKER_TOKEN=tokens["worker"])
            start("runtime", FLYWHEEL_WORKER_TOKEN=tokens["central"])
            r = at(sibling, "review")
            assert any(e.get("phase")=="preparing_example" for e in r["events"])
            api(hub, progress_path, tokens["central"], update, 409)
            api(hub, "/api/runs/" + r["id"], tokens["stranger"], status=404)
            for base in (local, hub):
                for user in ("viewer", "admin", "reviewer", "stranger"):
                    api(base, "/api/runs/" + r["id"], tokens[user], status=404)
                    state = api(base, "/api/state", tokens[user])
                    assert bool(state["approvals"]) == (user == "reviewer")
                    if user == "reviewer":
                        # A run sent to you for review is in your list as well as
                        # in approvals, so the approvals view has something to
                        # show. Earlier runs in this fixture were sent to the same
                        # reviewer, so this asks for the run, not for only it.
                        assert r["id"] in [run["id"] for run in state["runs"]]
                        assert r["id"] in [run["id"] for run in api(base, "/api/runs", tokens[user])["runs"]]
                    else:
                        assert api(base, "/api/runs", tokens[user])["runs"] == []
                        assert state["runs"] == []
            assert api(hub, "/api/worker/demand", tokens["other-worker"]) == []
            assert api(hub, "/api/worker/claim", tokens["other-worker"],
                       {"adapters":["demo"], "run_id":r["id"]}) is None
            api(
                hub,
                "/api/runs/" + r["id"] + "/decision",
                tokens["editor"],
                {"attempt": 1, "cursor": 2, "decision": "approve", "note": ""},
                403,
            )
            api(hub, "/api/templates", tokens["viewer"], r["workflow"], 403)
            draft = {"kind": "skill", "name": "Release check", "body": "Pinned release checklist"}
            api(local, "/api/resources", tokens["viewer"], draft, 403)
            api(hub, "/api/resources", tokens["reviewer"], draft, 403)
            old = api(local, "/api/resources", tokens["editor"], draft)["revision"]
            replacement = dict(draft, parent=old, body="Updated release checklist")
            current = api(hub, "/api/resources", tokens["admin"], replacement)["revision"]
            api(local, "/api/resources", tokens["editor"], replacement, 409)
            api(local, "/api/resources", tokens["editor"], dict(replacement, parent=current, archived=True))
            entries = api(hub, "/api/resources", tokens["viewer"])
            assert any(v["revision"] == old and v["body"] == draft["body"] for v in entries)
            w = json.loads(json.dumps(r["workflow"]))
            w["steps"][0].update(prompt="prompt-evidence-v1", skills=[old], adapter="unregistered-agent")
            template = api(hub, "/api/templates", tokens["editor"], w)["id"]
            launch_args = dict(template_id=template, brief="Verify resource revisions", reviewer="reviewer", target="central")
            api(hub, "/api/runs", tokens["editor"], dict(launch_args, runtimes={"1":"demo"}), 400)
            api(hub, "/api/runs", tokens["editor"], launch_args, 400)
            api(hub, "/api/runs", tokens["editor"], dict(launch_args, runtimes={"0":"custom"}), 400)
            for runtime in ("hermes", "pi", "opencode", "sandbox-model"):
                changed = api(local, "/api/runs", tokens["editor"], dict(launch_args, runtimes={"0":runtime}))
                recorded = at(changed, "review")
                evidence = recorded["artifacts"][0]["artifact"]["body"]
                if runtime == "sandbox-model":
                    assert "Test evidence for reviewer" in evidence
                else:
                    assert draft["body"] in evidence and replacement["body"] not in evidence
                    assert "Identify anything that still needs verification." in evidence
                assert recorded["workflow"]["steps"][0]["adapter"] == runtime
            expired = api(local, "/api/runs", tokens["editor"], dict(launch_args, runtimes={"0":"deadline"}))
            failure = at(expired, "failed")
            assert "deadline" in failure["events"][-1]["message"].lower()
            w["steps"][0]["skills"] = ["prompt-evidence-v1"]
            api(hub, "/api/templates", tokens["editor"], w, 400)
            review(r, "revise", "Include release evidence")
            v = at(r, "review")
            assert (
                len(v["artifacts"]) == 2
                and "Include release evidence" in v["artifacts"][1]["artifact"]["body"]
            )
            review(r, "approve", status=409)
            assert review(v, "approve", base=local)["status"] == "completed"
            central.terminate()
            central.wait(timeout=20)
            central = start("hub", FLYWHEEL_BIND=f"127.0.0.1:{hub_port}")
            wait(lambda: get(r)["status"] == "completed")
            # Real HTTP round trips against local fixture implementations of both protocols.
            for adapter in ("model", "custom"):
                w = json.loads(json.dumps(r["workflow"]))
                w["steps"][0].update(adapter=adapter, ceiling_cents=3)
                w["budget_cents"] = 3
                id = api(hub, "/api/templates", tokens["editor"], w)["id"]
                result = at(launch(id), "review")
                assert result["spent_cents"] == 3
                if adapter == "custom":
                    assert result["artifacts"][0]["artifact"]["url"].endswith("/pull/7")
            filters = "/api/outcomes?repo=Example%2FWidgets&kind=pr&pr=7"
            for base in (local, hub):
                outcomes = api(base, filters, tokens["editor"])
                assert outcomes["total"] == 1
                row = outcomes["items"][0]
                assert (row["repository"], row["pr"], row["run_id"]) == ("example/widgets", 7, result["id"])
                assert row["ordinal"] == 0 and row["attempt"] == 1
                assert api(base, filters.replace("Widgets", "Unknown"), tokens["editor"])["total"] == 0
                hidden = api(base, filters, tokens["stranger"])
                assert hidden["total"] == 0 and hidden["repositories"] == []
                api(base, "/api/outcomes?pr=7", tokens["editor"], status=400)
            assert at(launch(id), "budget_blocked")["artifacts"] == []
            # Real one-shot worker in the Fargate execution mode, running on this host.
            cloud = launch("delivery", "fargate")
            jobs = api(hub, "/api/worker/demand", tokens["cloud"])
            assert [j["id"] for j in jobs] == [cloud["id"]]
            preview = subprocess.check_output(
                [
                    sys.executable,
                    str(ROOT / "infra/fargate/dispatch.py"),
                    str(ROOT / "infra/fargate/dispatcher.example.json"),
                ],
                env=dict(env, FLYWHEEL_WORKER_TOKEN=tokens["cloud"]),
                text=True,
                timeout=10,
            )
            (request,) = json.loads(preview)
            assert request["launchType"] == "FARGATE" and request["count"] == 1
            override = request["overrides"]["containerOverrides"][0]["environment"]
            assert override == [{"name": "FLYWHEEL_RUN_ID", "value": cloud["id"]}]

            assert api(hub, "/api/worker/demand", tokens["worker"]) == []
            p = start(
                "task",
                FLYWHEEL_WORKER_TOKEN=tokens["cloud"],
                FLYWHEEL_RUN_ID=cloud["id"],
            )
            assert p.wait(timeout=6) == 0
            final = at(cloud, "review")
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:

                def race(_):
                    req = Request(
                        hub + "/api/runs/" + final["id"] + "/decision",
                        data=json.dumps(
                            {
                                "cursor": 2,
                                "attempt": 1,
                                "decision": "approve",
                                "note": "",
                            }
                        ).encode(),
                        headers={
                            "Authorization": "Bearer " + tokens["reviewer"],
                            "Content-Type": "application/json",
                        },
                    )
                    try:
                        with urlopen(req, timeout=10) as res:
                            return res.status
                    except HTTPError as e:
                        return e.code

                assert sorted(pool.map(race, range(2))) == [200, 409]
            start("runtime", FLYWHEEL_WORKER_TOKEN=tokens["admin-worker"])
            coding = dict(template_id="hermes-coding", target="central", reviewer="reviewer")
            api(hub, "/api/runs", tokens["admin"], dict(coding,brief="override",runtimes={"0":"demo"}), 400)
            for brief, expected in (("good patch","review"),("failed check","failed"),("omit result","failed")):
                run = api(local, "/api/runs", tokens["admin"], dict(coding,brief=brief))
                def final_coding_state():
                    state = api(hub, "/api/runs/"+run["id"], tokens["admin"])
                    return state if state["status"] == expected else None
                state = wait(final_coding_state)
                if brief == "omit result":
                    assert not state["artifacts"]
                else:
                    assert state["artifacts"][0]["artifact"]["tests_passed"] == (brief == "good patch")
                if brief == "good patch":
                    api(local, "/api/runs/"+run["id"]+"/stop", tokens["stranger"], {"attempt":1}, 404)
                    assert review(state, "approve", base=local)["status"] == "completed"
                    api(hub, "/api/runs/"+run["id"]+"/stop", tokens["admin"], {"attempt":1}, 409)
            stopped = api(local, "/api/runs", tokens["admin"], dict(coding,brief="good patch"))
            assert api(local, "/api/runs/"+stopped["id"]+"/stop", tokens["admin"], {"attempt":1})["status"] == "cancelled"
            if os.environ.get("FLYWHEEL_BROWSER_TEST") == "1":
                from browser import verify

                verify(ROOT, local, hub, tokens)
            print(
                "PASS · paired execution, permissions, revision, duplicate decisions, restart, model + HTTP adapters, budgets, Fargate worker contract"
            )
        finally:
            for p in procs:
                if p.poll() is None:
                    if sys.platform == "win32":
                        stop(p)
                    else:
                        p.terminate()
            for p in procs:
                try:
                    p.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
            fake.shutdown()
            fake.server_close()


if __name__ == "__main__":
    main()
