"""Two scripted tasks for checking the adaptive pilot without an external provider."""

import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .__main__ import FIXTURE, ROOT, create_repository, regression
from .agent_pilot import campaign
from .snapshot import digest

BROKER = "runtime/native-build/broker.py"
SUPERVISOR = "runtime/native-build/supervisor.py"
WITNESSES = [(SUPERVISOR, 199), (SUPERVISOR, 33), (SUPERVISOR, 19), (BROKER, 47)]
FLYWHEEL_SHA = "67b018b6b2a32a6a8bae58bc054978f2797451e4"


class ScriptedDriver:
    def __init__(self, directory):
        self.directory = directory
        self.calendar = directory / "mirror"
        self.revisions = create_repository(self.calendar)
        self.patch = (FIXTURE / "known-fix.patch").read_text()

    def profile(self):
        def task(key, prompt, mirror, repo, sha, paths, verifier):
            return {
                "id": key,
                "prompt": prompt,
                "mirror": str(mirror),
                "verification_digest": verifier,
                "grant": {"owner": "offline-fixture", "repository": repo, "sha": sha, "paths": paths},
            }

        return {
            "campaign": "adaptive-demo",
            "model": "recording-agent-v1",
            "max_turns": 5,
            "seed": 19,
            "max_output_tokens": 512,
            "total_microusd": 400,
            "tasks": [
                task(
                    "calendar",
                    "Return a unified patch excluding weekends from business_days.",
                    self.calendar,
                    "fixture/calendar",
                    self.revisions["base_sha"],
                    ["business_days.py"],
                    self.revisions["test_inputs_digest"].removeprefix("sha256:"),
                ),
                task(
                    "callback",
                    "Locate dispatch, binding, default parameter and default function for Supervisor.work.",
                    ROOT,
                    "genesis-nexus/flywheel",
                    FLYWHEEL_SHA,
                    ["AGENTS.md", SUPERVISOR, BROKER],
                    digest(WITNESSES),
                ),
            ],
        }

    def send_once(self, raw, *, request_id, max_cost_microusd, trial_id):
        if max_cost_microusd < 1:
            raise ValueError("Fixture allowance exhausted")
        payload = json.loads(raw)
        history = payload["messages"]
        results = [json.loads(m["content"]) for m in history if m["role"] == "tool"]
        calls, answer = [], None
        if "unified patch excluding weekends" in history[1]["content"]:
            if not results:
                calls = [("read_lines", {"path": "business_days.py", "start": 4, "end": 9})]
            elif any("weekday() <= 5" in line["text"] for line in results[0]["lines"]):
                answer = self.patch
        elif not results:
            if any(d["function"]["name"] == "relationships" for d in payload["tools"]):
                calls = [("relationships", {"symbol": "Supervisor.work", "query": "broker patch"})]
            else:
                calls = [
                    ("search", {"path": p, "text": s})
                    for p, s in (
                        (SUPERVISOR, "self.broker(provider"),
                        (SUPERVISOR, "self.broker = broker"),
                        (SUPERVISOR, "broker=provider_patch"),
                        (BROKER, "def provider_patch("),
                    )
                ]
        elif "excerpts" in results[0]:
            answer = "\n".join(f"{r['path']}:{r['start']}" for r in results[0]["excerpts"][:4])
        else:
            answer = "\n".join(f"{r['path']}:{r['line']}" for result in results for r in result["matches"])
        msg = {"role": "assistant", "content": answer}
        if calls:
            msg["tool_calls"] = [
                {
                    "type": "function",
                    "id": f"call-{i}",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
                for i, (name, args) in enumerate(calls)
            ]
        response = {
            "id": "fixture-" + request_id,
            "model": payload["model"],
            "choices": [{"message": msg, "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 24},
        }
        return {
            "request_id": request_id,
            "payload_sha256": sha256(raw).hexdigest(),
            "cost_microusd": 1,
            "response": response,
        }

    def verify(self, task_id, identity, verification_digest, candidate):
        if task_id == "callback":
            expected = {f"{path}:{line}" for path, line in WITNESSES}
            return verification_digest == digest(WITNESSES) and expected == set(candidate.splitlines())
        # Only this known, locally supplied fixture patch is eligible for execution here.
        if (
            verification_digest != self.revisions["test_inputs_digest"].removeprefix("sha256:")
            or candidate != self.patch
            or identity["sha"] != self.revisions["base_sha"]
        ):
            return False
        with TemporaryDirectory(dir=self.directory) as tmp:
            base = regression(self.calendar, identity["sha"], Path(tmp) / "base")
            head = regression(self.calendar, identity["sha"], Path(tmp) / "head", candidate)
            return (
                "Weekend days are excluded" in base.stderr
                and base.returncode == 1
                and head.returncode == 0
                and "Ran 1 test" in head.stderr
            )


def run_demo(root):
    with TemporaryDirectory() as tmp:
        driver = ScriptedDriver(Path(tmp))
        return campaign(
            root,
            driver.profile(),
            driver,
            source="scripted-fixture",
            driver_digest=sha256(Path(__file__).read_bytes()).hexdigest(),
        )
