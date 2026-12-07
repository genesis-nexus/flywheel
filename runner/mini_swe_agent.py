"""mini-swe-agent as the agent stage of the coding worker (one adapter of runner/harnesses.py).

The Hermes coding runner owns checkout, patch collection, the independent check and
receipts. This module only supplies the command that runs inside the agent container
and maps mini-swe-agent's exit status to an artifact outcome.
"""
import json
import re

AGENT = "mini-swe-agent"
# Hard ceiling for the agent stage in hermes_coding.coding_artifact.
STAGE_SECONDS = 600
DEFAULTS = dict(step_limit=50, cost_limit=0.5, wall_time_limit_seconds=540, command_timeout=60)
RESULT_PREFIX = "FLYWHEEL_MINI_RESULT "
RESULT_BYTES = 16000
INCOMPLETE = ("LimitsExceeded", "TimeExceeded", "RepeatedFormatError")

# Runs inside the agent container: `python3 -I -c GUEST <settings-json>` with the step
# context on stdin. Agent chatter goes to stderr. The only stdout is one bounded result line.
GUEST = r'''
import hashlib, json, os, sys
out, sys.stdout = sys.stdout, sys.stderr
ctx, cfg = json.load(sys.stdin), json.loads(sys.argv[1])
os.environ.setdefault("OPENAI_API_KEY", "none")
from minisweagent.agents.default import DefaultAgent
from minisweagent.config import builtin_config_dir, get_config_from_spec
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models import get_model

def text(v):
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
parts = [text(ctx.get("instruction") or "")]
for key, title in (("brief", "Brief"), ("previous", "Previous attempt"), ("feedback", "Reviewer feedback")):
    if ctx.get(key):
        parts.append(title + ":\n" + text(ctx[key]))
for note in ctx.get("followups") or []:
    parts.append("Follow-up from the operator:\n" + text(note))
parts.append("Work only inside the current directory, which is the repository checkout. "
             "It has no .git directory; do not create one. Leave the files you changed in place.")
conf = get_config_from_spec(str(builtin_config_dir / "mini.yaml"))
model_conf = dict(conf.get("model", {}))
model_conf.update(model_name="openai/" + cfg["model"], model_kwargs={"api_base": cfg["base_url"], "drop_params": True})
if cfg.get("model_class"):
    model_conf["model_class"] = cfg["model_class"]
agent_conf = conf.get("agent", {})
env = LocalEnvironment(cwd=cfg.get("cwd", "/work"), timeout=cfg["command_timeout"], env=conf.get("environment", {}).get("env", {}))
agent = DefaultAgent(get_model(config=model_conf), env,
                     system_template=agent_conf["system_template"], instance_template=agent_conf["instance_template"],
                     step_limit=cfg["step_limit"], cost_limit=cfg["cost_limit"],
                     wall_time_limit_seconds=cfg["wall_time_limit_seconds"])
error = ""
try:
    status = agent.run("\n\n".join(parts)).get("exit_status", "")
except Exception as exc:
    status, error = type(exc).__name__, "uncaught"
data = agent.serialize()
raw = json.dumps(data, ensure_ascii=False).encode()
commands = []
for m in data["messages"]:
    for a in (m.get("extra") or {}).get("actions") or []:
        commands.append(" ".join(str(a.get("command", "")).split())[:160])
info = data["info"]
result = dict(exit_status=status or "Unknown", error=error, steps=len(commands), api_calls=info["model_stats"]["api_calls"],
              cost=round(info["model_stats"]["instance_cost"], 6), mini_version=info.get("mini_version", ""),
              trajectory_sha256=hashlib.sha256(raw).hexdigest(), trajectory_bytes=len(raw),
              commands=commands[:30], submission=(info.get("submission") or "")[:400])
line = ("FLYWHEEL_MINI_RESULT " + json.dumps(result, ensure_ascii=False))
while len(line.encode()) > 15000 and result["commands"]:
    result["commands"] = result["commands"][:-5]
    line = "FLYWHEEL_MINI_RESULT " + json.dumps(result, ensure_ascii=False)
out.write(line + "\n")
out.flush()
sys.exit(1 if error else 0)
'''


def validate(p):
    """Normalize the mini-swe-agent settings of a coding profile."""
    from .hermes_coding import CodingError
    raw = p.get("mini", {})
    if not isinstance(raw, dict) or set(raw) - {*DEFAULTS, "model_class"}:
        raise CodingError("Unknown mini-swe-agent setting")
    s = {**DEFAULTS, **raw}
    for key, low, high in (("step_limit", 1, 250), ("cost_limit", 0, 10),
                           ("wall_time_limit_seconds", 30, STAGE_SECONDS - 30), ("command_timeout", 1, 300)):
        v = s[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high or (key == "cost_limit" and v == 0):
            raise CodingError(f"mini-swe-agent {key} must be between {low} and {high}")
    if s["step_limit"] != int(s["step_limit"]):
        raise CodingError("mini-swe-agent step_limit must be a whole number")
    cls = s.get("model_class")
    if cls is not None and (not isinstance(cls, str) or not re.fullmatch(r"[A-Za-z0-9_.]+", cls)):
        raise CodingError("Invalid mini-swe-agent model class")
    p["mini"] = s
    return p


def command(profile, base_url=None):
    """Inner command that runs mini-swe-agent. The step context arrives on stdin.

    Under runner/harness_guest.py the endpoint is the loopback meter, so the adapter passes the
    "{base_url}" placeholder. The guest fills it in, which is how subscription profiles work.
    """
    settings = dict(profile["mini"], model=profile["model"], base_url=base_url or profile["base_url"])
    settings["step_limit"] = int(settings["step_limit"])
    return "python3", ["-I", "-c", GUEST, json.dumps(settings)]


def parse(raw):
    """Return the guest's result dict, or None when the container produced none."""
    for line in reversed(raw.decode("utf-8", "replace").splitlines()):
        if line.startswith(RESULT_PREFIX):
            try:
                value = json.loads(line[len(RESULT_PREFIX):])
            except ValueError:
                return None
            return value if isinstance(value, dict) and isinstance(value.get("exit_status"), str) else None
    return None


def outcome(result):
    """Map an exit status to 'submitted', 'incomplete' or 'failed'."""
    status = result["exit_status"]
    if result.get("error"):
        return "failed"
    return "submitted" if status == "Submitted" else "incomplete" if status in INCOMPLETE else "failed"


def evidence(result):
    """Bounded text for the artifact body."""
    lines = [f"mini-swe-agent {result.get('mini_version', '')}: {result['exit_status']}",
             f"Steps: {result.get('steps')}, model calls: {result.get('api_calls')}, cost: ${result.get('cost')}",
             f"Trajectory: {result.get('trajectory_bytes')} bytes, SHA-256 {result.get('trajectory_sha256')}"]
    if result.get("commands"):
        lines.append("Commands (first %d):" % len(result["commands"]))
        lines += [f"  {n}. {c}" for n, c in enumerate(result["commands"], 1)]
    return "\n".join(lines)
