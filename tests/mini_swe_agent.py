"""mini-swe-agent coding worker: profile rules, status mapping, the in-container guest and runner wiring.

The guest test needs `pip install mini-swe-agent` and skips without it. The runner test uses a fake
container engine, so it checks wiring only. Real containers are covered by tests/hermes_coding.py.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner import harnesses, mini_swe_agent as mini
from runner.hermes_coding import CodingError, coding_artifact, validate_profile

try:
    import minisweagent  # noqa: F401
    HAVE_MINI = True
except ImportError:
    HAVE_MINI = False

PATCH = ("diff --git a/value b/value\n--- a/value\n+++ b/value\n@@ -1 +1 @@\n-before\n+after\n")

# The rubric reads allowed paths from the brief; the fixture patch touches only `value`.
BRIEF = "Make it say after.\n\n## Files in scope\n\n- `value`\n"


def base_profile(root, **extra):
    repo = root / "repo"
    fresh = not repo.exists()
    repo.mkdir(exist_ok=True)
    git = lambda *a: subprocess.check_output(["git", "-C", str(repo), *a], text=True).strip()
    if fresh:
        git("init", "-q")
        (repo / "value").write_text("before\n")
        git("add", "value")
        git("-c", "user.name=F", "-c", "user.email=f@example.invalid", "commit", "-qm", "base")
    return dict(agent="mini-swe-agent", repository="acme/fixture", checkout="repo", revision=git("rev-parse", "HEAD"),
                hermes_image="flywheel-mini-swe-agent:test", verifier_image="verifier", network="models",
                model="fixture-model", base_url="http://models/v1", check="/opt/check", **extra)


class ModelServer(BaseHTTPRequestHandler):
    """Scripted OpenAI-compatible endpoint: one bash tool call per request."""
    commands = []
    seen = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).seen.append(body)
        command = type(self).commands.pop(0) if type(self).commands else "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
        if command == "REJECT":
            data = json.dumps({"error": {"message": "bad key", "type": "invalid_request_error", "code": "invalid_api_key"}}).encode()
            self.send_response(401)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        reply = {"id": "x", "object": "chat.completion", "created": 0, "model": body["model"],
                 "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                     "role": "assistant", "content": "step",
                     "tool_calls": [{"id": "call_%d" % len(type(self).seen), "type": "function",
                                     "function": {"name": "bash", "arguments": json.dumps({"command": command})}}]}}],
                 "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class MiniTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_profile_defaults_and_limits(self):
        p = validate_profile(base_profile(self.root), self.root)
        self.assertEqual(p["mini"], mini.DEFAULTS)
        entry, args = mini.command(p)
        self.assertEqual(entry, "python3")
        settings = json.loads(args[-1])
        self.assertEqual((settings["model"], settings["base_url"], settings["step_limit"]),
                         ("fixture-model", "http://models/v1", 50))
        self.assertLess(settings["wall_time_limit_seconds"], mini.STAGE_SECONDS)
        for bad in (dict(step_limit=0), dict(step_limit=999), dict(cost_limit=0), dict(cost_limit=99),
                    dict(wall_time_limit_seconds=600), dict(model_class="a b"), dict(unknown=1), dict(step_limit=True)):
            with self.assertRaises(CodingError, msg=bad):
                validate_profile(base_profile(self.root, mini=bad), self.root)
        with self.assertRaises(CodingError):
            validate_profile(dict(base_profile(self.root), agent="other"), self.root)
        self.assertEqual(validate_profile({k: v for k, v in base_profile(self.root).items() if k != "agent"}, self.root)["agent"],
                         harnesses.DEFAULT_AGENT)
        self.assertEqual(validate_profile({**base_profile(self.root), "agent": "hermes"}, self.root)["agent"], "hermes")

    def test_status_mapping(self):
        mk = lambda status, error="": dict(exit_status=status, error=error)
        self.assertEqual(mini.outcome(mk("Submitted")), "submitted")
        for status in ("LimitsExceeded", "TimeExceeded", "RepeatedFormatError"):
            self.assertEqual(mini.outcome(mk(status)), "incomplete")
        self.assertEqual(mini.outcome(mk("AuthenticationError")), "failed")
        self.assertEqual(mini.outcome(mk("Submitted", "uncaught")), "failed")
        self.assertIsNone(mini.parse(b"noise\n"))
        self.assertIsNone(mini.parse(b"FLYWHEEL_MINI_RESULT {not json\n"))
        self.assertEqual(mini.parse(b'x\nFLYWHEEL_MINI_RESULT {"exit_status":"Submitted"}\n')["exit_status"], "Submitted")

    @unittest.skipUnless(HAVE_MINI, "requires mini-swe-agent")
    def test_guest_runs_real_agent_loop_against_openai_compatible_endpoint(self):
        work = self.root / "work"
        work.mkdir()
        (work / "value").write_text("before\n")
        ModelServer.seen = []
        ModelServer.commands = ["printf 'after\\n' > value", "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"]
        server = HTTPServer(("127.0.0.1", 0), ModelServer)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        profile = validate_profile(base_profile(self.root), self.root)
        settings = dict(profile["mini"], model="fixture-model", base_url=f"http://127.0.0.1:{server.server_port}/v1",
                        cwd=str(work), step_limit=5)
        env = dict(os.environ, HOME=str(self.root), MSWEA_CONFIGURED="true", MSWEA_COST_TRACKING="ignore_errors")
        context = dict(instruction="Edit value", brief="make it say after", feedback="", previous=None, followups=["be quick"])
        run = subprocess.run([sys.executable, "-I", "-c", mini.GUEST, json.dumps(settings)], input=json.dumps(context).encode(),
                             capture_output=True, env=env, timeout=120)
        result = mini.parse(run.stdout)
        self.assertEqual(run.returncode, 0, run.stderr.decode()[-2000:])
        self.assertEqual(result["exit_status"], "Submitted")
        self.assertEqual(result["api_calls"], 2)
        self.assertEqual(result["commands"][0], "printf 'after\\n' > value")
        self.assertEqual((work / "value").read_text(), "after\n")
        self.assertEqual(len(result["trajectory_sha256"]), 64)
        self.assertEqual(ModelServer.seen[0]["model"], "fixture-model")
        prompt = json.dumps(ModelServer.seen[0]["messages"])
        self.assertIn("make it say after", prompt)
        self.assertIn("be quick", prompt)
        self.assertEqual(mini.outcome(result), "submitted")
        # A step limit maps to LimitsExceeded, not a crash.
        ModelServer.commands = ["echo working"] * 5
        run = subprocess.run([sys.executable, "-I", "-c", mini.GUEST, json.dumps(dict(settings, step_limit=2))],
                             input=json.dumps(context).encode(), capture_output=True, env=env, timeout=120)
        result = mini.parse(run.stdout)
        self.assertEqual(result["exit_status"], "LimitsExceeded")
        self.assertEqual(mini.outcome(result), "incomplete")
        # A rejected credential is a failed run with a nonzero exit.
        ModelServer.commands = ["REJECT"]
        run = subprocess.run([sys.executable, "-I", "-c", mini.GUEST, json.dumps(settings)],
                             input=json.dumps(context).encode(), capture_output=True, env=env, timeout=60)
        self.assertNotEqual(run.returncode, 0)
        self.assertEqual(mini.outcome(mini.parse(run.stdout)), "failed")

    def fake_engine(self, agent_result, patch_text=PATCH):
        tools = self.root / "bin"
        tools.mkdir(exist_ok=True)
        calls = self.root / "calls.jsonl"
        script = ("#!" + sys.executable + "\nimport json,sys\n"
                  "a=sys.argv[1:]\nopen(%r,'a').write(json.dumps(a)+'\\n')\n"
                  "if a[0]!='run': sys.exit(0)\n"
                  "stage=a[a.index('--name')+1].rsplit('-',1)[1]\n"
                  "if stage=='agent': sys.stdout.write(%r)\n"
                  "if stage=='diff': sys.stdout.write(%r)\n"
                  # The verifier image runs the runner's own checker on the mounted inputs, so do the same.
                  "if stage=='rubric':\n"
                  "    import subprocess\n"
                  "    inputs=[v.split(':/inputs')[0] for v in a if v.endswith(':/inputs:ro')][0]\n"
                  "    cmd=a[a.index('--entrypoint')+1:]\n"
                  "    args=[x.replace('/inputs/',inputs+'/') for x in cmd[cmd.index('rubric',3)+1:]]\n"
                  "    r=subprocess.run([sys.executable,'-I',inputs+'/rubric.py']+args,stdout=subprocess.PIPE)\n"
                  "    sys.stdout.flush(); sys.stdout.buffer.write(r.stdout); sys.exit(r.returncode)\n"
                  ) % (str(calls), agent_result, patch_text)
        (tools / "docker").write_text(script)
        (tools / "docker").chmod(0o755)
        return tools, calls

    def run_artifact(self, agent_result, patch_text=PATCH, **extra):
        if agent_result:
            # The guest appends its own result line after the harness output.
            agent_result += "FLYWHEEL_HARNESS_RESULT " + json.dumps(dict(
                exit_code=0, timed_out=False, error="", wall_seconds=1.5,
                meter=dict(requests=2, errors=0, prompt_tokens=10, completion_tokens=4, cached_tokens=0, model_seconds=0.5))) + "\n"
        tools, calls = self.fake_engine(agent_result, patch_text)
        profile = validate_profile(base_profile(self.root, **extra), self.root)
        job = dict(instruction="Edit value", brief=BRIEF, feedback="", previous=None)
        with patch.dict(os.environ, PATH=str(tools) + os.pathsep + os.environ["PATH"], MODEL_KEY="k"):
            artifact = coding_artifact(profile, job)
        return artifact, [json.loads(line) for line in calls.read_text().splitlines()]

    @unittest.skipIf(os.name == "nt", "POSIX executable fixture")
    def test_runner_wiring_and_outcomes(self):
        ok = 'FLYWHEEL_MINI_RESULT ' + json.dumps(dict(exit_status="Submitted", error="", steps=2, api_calls=2, cost=0.01,
                                                      mini_version="2.4.6", trajectory_sha256="a" * 64, trajectory_bytes=10,
                                                      commands=["ls", "echo done"])) + "\n"
        artifact, calls = self.run_artifact(ok,key_env="MODEL_KEY")
        self.assertTrue(artifact["tests_passed"])
        self.assertTrue(artifact["label"].startswith("mini-swe-agent patch"))
        self.assertIn("mini-swe-agent 2.4.6: Submitted", artifact["body"])
        self.assertIn("1. ls", artifact["body"])
        self.assertIn(PATCH.strip(), artifact["body"])
        agent = next(c for c in calls if c[0] == "run" and any(x.endswith("-agent") for x in c))
        self.assertIn("MSWEA_COST_TRACKING", agent[-1])
        guest = agent[agent.index("-c") + 1]
        self.assertIn("RESULT_PREFIX", guest)
        self.assertIn("def make_handler", guest)
        self.assertEqual(agent[agent.index("-c") + 2], "direct")
        self.assertIn("OPENAI_API_KEY", agent)
        self.assertEqual(agent[agent.index("--network") + 1], "models")
        self.assertNotIn("HERMES_HOME=/tmp/hermes", agent)

        limited = ok.replace("Submitted", "LimitsExceeded")
        artifact, _ = self.run_artifact(limited)
        self.assertFalse(artifact["tests_passed"])
        self.assertIn("agent stopped: LimitsExceeded", artifact["label"])

        for bad in ("", "FLYWHEEL_MINI_RESULT " + json.dumps(dict(exit_status="AuthenticationError", error="uncaught")) + "\n"):
            with self.assertRaisesRegex(CodingError, "mini-swe-agent did not complete"):
                self.run_artifact(bad)
        with self.assertRaisesRegex(CodingError, "empty Git diff"):
            self.run_artifact(ok, patch_text="")
        with self.assertRaisesRegex(CodingError, "larger than the 24,000-byte limit"):
            self.run_artifact(ok, patch_text=PATCH + "+" + "x" * 25000 + "\n")


if __name__ == "__main__":
    unittest.main()
