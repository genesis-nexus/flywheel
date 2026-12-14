"""Coding harness adapters for the agent stage of the coding worker.

The Hermes coding runner owns checkout, patch collection, the independent check, receipts and
`tests_passed`. An adapter only says how one harness is launched inside the agent container.
Every non-Hermes harness runs under runner/harness_guest.py, which serves an OpenAI-compatible
Chat Completions endpoint on loopback, forwards it (to the desktop subscription connection or
straight to the profile's endpoint) and counts the tokens that pass through. That makes the
token counts comparable across harnesses and lets all of them use the same ChatGPT plan.

An adapter is a function `profile -> spec` returning:
  argv    the harness command. Placeholders: {base_url} {origin} {model} {home} {task} {task_file}
  env     extra environment variables (placeholders allowed)
  files   {path: content} written before launch (placeholders allowed)
  stdin   "task" (prompt text), "context" (raw step context JSON) or None

Profile field "driver" picks how the harness is driven: "native" (default, the adapter's own headless
command above) or "acp" (the Agent Client Protocol over stdio, for the harnesses in ACP_COMMANDS). The
model endpoint, metering and subscription transport are identical in both, so the two can be compared.
"""
import json
from pathlib import Path
import re

HERMES = "hermes"
NAMES = (HERMES, "mini-swe-agent", "pi", "opencode", "freehand", "goose")
# The agent stage is killed by the runner at 600 seconds. The guest stops the harness earlier so the
# patch is still collected and checked (and reported as incomplete, never as a pass).
STAGE_SECONDS = 600
DEFAULT_TIMEOUT = 570
RESULT_PREFIX = "FLYWHEEL_HARNESS_RESULT "
RESULT_BYTES = 24000
MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}")


def _json(value):
    return json.dumps(value, indent=2)


def _mini(profile):
    from . import mini_swe_agent
    entry, args = mini_swe_agent.command(profile, base_url="{base_url}")
    return dict(argv=[entry, *args], env={"MSWEA_CONFIGURED": "true", "MSWEA_COST_TRACKING": "ignore_errors"},
                stdin="context")


def _pi(profile):
    models = {"providers": {"flywheel": {"baseUrl": "{base_url}", "api": "openai-completions", "apiKey": "local-session",
                                         "models": [{"id": "{model}"}]}}}
    return dict(argv=["pi", "--mode", "json", "--provider", "flywheel", "--model", "{model}", "--no-session", "{task}"],
                env={"PI_CODING_AGENT_DIR": "{home}/pi"}, files={"{home}/pi/models.json": _json(models)})


def _opencode(profile):
    # Config schema of opencode 1.19.6 (`provider`, `npm`, `options`), verified on a real run. The docs for a newer
    # "native" format (`providers`, `package`, `settings`) are ignored by this version with a compatibility warning.
    config = {"$schema": "https://opencode.ai/config.json", "model": "flywheel/{model}",
              "provider": {"flywheel": {"npm": "@ai-sdk/openai-compatible", "name": "Flywheel",
                                        "options": {"baseURL": "{base_url}", "apiKey": "local-session"},
                                        "models": {"{model}": {"name": "{model}"}}}}}
    return dict(argv=["opencode", "run", "--auto", "--format", "json", "-m", "flywheel/{model}", "{task}"],
                env={"OPENCODE_CONFIG": "{home}/opencode/opencode.json", "FLYWHEEL_API_KEY": "local-session",
                     "OPENCODE_DISABLE_AUTOUPDATE": "1", "XDG_DATA_HOME": "{home}/opencode/data",
                     "XDG_CONFIG_HOME": "{home}/opencode/config", "XDG_CACHE_HOME": "{home}/opencode/cache"},
                files={"{home}/opencode/opencode.json": _json(config)})


def _freehand(profile):
    return dict(argv=["freehand", "--provider", "openai-chat", "--api-base", "{base_url}", "--model", "{model}",
                      "--api-key-env", "OPENAI_API_KEY", "-p", "-", "--json"],
                env={"FREEHAND_HOME": "{home}/freehand"}, stdin="task")


def _goose(profile):
    # goose 1.61 sends gpt-5/6 style model names to /v1/responses, which the metered shim does not serve. A custom
    # provider with a neutral model name stays on chat completions; the shim sets the real model upstream.
    provider = {"name": "flywheel", "engine": "openai", "display_name": "Flywheel", "description": "metered loopback",
                "api_key_env": "FLYWHEEL_API_KEY", "base_url": "{base_url}/chat/completions",
                "models": [{"name": "bench-model", "context_limit": 128000}], "supports_streaming": True,
                "requires_auth": False}
    return dict(argv=["goose", "run", "--no-session", "-i", "-"],
                files={"{home}/goose/config/goose/custom_providers/flywheel.json": _json(provider)},
                env={"GOOSE_PROVIDER": "flywheel", "GOOSE_MODEL": "bench-model", "FLYWHEEL_API_KEY": "local-session",
                     "GOOSE_MODE": "auto", "GOOSE_DISABLE_KEYRING": "1",
                     "XDG_CONFIG_HOME": "{home}/goose/config", "XDG_DATA_HOME": "{home}/goose/data",
                     "XDG_STATE_HOME": "{home}/goose/state"}, stdin="task")


def _hermes(profile):
    """Hermes through the same meter. Used only for the benchmark control (profile "metered": true)."""
    return dict(argv=["hermes", "chat", "--quiet", "--query-file", "-", "--toolsets", profile.get("toolsets", "file"),
                      "--provider", "custom", "--model", "{model}", "--base-url", "{base_url}"], stdin="context")


DRIVERS = ("native", "acp")
# ACP agent command per harness. pi has no ACP mode of its own: `pi-acp` is a separate npm adapter that
# starts `pi`. mini-swe-agent and freehand do not publish an ACP mode. Pins: runner/images/<name>/Dockerfile sets
# FLYWHEEL_ACP_PROTOCOL and FLYWHEEL_ACP_ADAPTER (goose@GOOSE_VERSION, opencode-ai@OPENCODE_VERSION, pi-acp@PI_ACP_VERSION).
# `hermes acp` ships in the Hermes image, which is pinned by digest; its recipe-level pin is not set yet.
ACP_COMMANDS = {HERMES: ["hermes", "acp"], "opencode": ["opencode", "acp"], "goose": ["goose", "acp"], "pi": ["pi-acp"]}
# Extra config an ACP launch needs on top of the native adapter's files and env (ACP has no flag for the model).
ACP_FILES = {
    "pi": lambda: {"{home}/pi/settings.json": _json({"defaultProvider": "flywheel", "defaultModel": "{model}"})},
    # hermes acp defaults to the full hermes-acp toolset (18 tools, ~31 KB of schemas per call). The native control
    # runs `--toolsets file`; platform_toolsets.acp gives ACP the same file-only tools.
    "hermes": lambda: {"{home}/hermes/config.yaml": _json({"model": {"provider": "custom", "default": "{model}", "base_url": "{base_url}"},
                                                         "platform_toolsets": {"acp": ["file"]}})},
}
ADAPTERS = {"mini-swe-agent": _mini, "pi": _pi, "opencode": _opencode, "freehand": _freehand, "goose": _goose,
            HERMES: _hermes}
# Default agent images. Build them with runner/images/<name>/Dockerfile and pin by digest.
IMAGES = {name: f"flywheel-{name}:local" for name in NAMES}


def uses_guest(profile):
    return profile.get("agent", HERMES) != HERMES or bool(profile.get("metered")) or profile.get("driver") == "acp"


def validate(profile):
    """Check the harness-related fields of a coding profile in place."""
    from .hermes_coding import CodingError
    if profile["agent"] not in NAMES:
        raise CodingError("Choose one of the coding agents: " + ", ".join(NAMES))
    if not isinstance(profile.get("metered", False), bool):
        raise CodingError("metered must be true or false")
    if not MODEL_ID.fullmatch(str(profile.get("model", ""))):
        raise CodingError("Invalid model identifier")
    if profile.setdefault("driver", "native") not in DRIVERS:
        raise CodingError("driver must be native or acp")
    if profile["driver"] == "acp" and profile["agent"] not in ACP_COMMANDS:
        raise CodingError("No ACP command is known for " + profile["agent"] + ". ACP harnesses: " + ", ".join(ACP_COMMANDS))
    timeout = profile.setdefault("harness_timeout_seconds", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 30 <= timeout <= STAGE_SECONDS - 15:
        raise CodingError(f"harness_timeout_seconds must be a whole number from 30 to {STAGE_SECONDS - 15}")
    if profile["agent"] == "mini-swe-agent":
        from .mini_swe_agent import validate as validate_mini
        validate_mini(profile)
        if profile["mini"]["wall_time_limit_seconds"] >= timeout:
            raise CodingError("mini-swe-agent wall_time_limit_seconds must be below harness_timeout_seconds")
    return profile


def command(profile):
    """Entrypoint and arguments of the agent container for a guest-run harness."""
    spec = ADAPTERS[profile["agent"]](profile)
    if profile.get("driver") == "acp":
        spec["argv"] = list(ACP_COMMANDS[profile["agent"]])
        spec.update(driver="acp", stdin=None)
        spec["files"] = {**(spec.get("files") or {}), **ACP_FILES.get(profile["agent"], dict)()}
    if profile["agent"] == HERMES:
        if profile.get("driver") == "acp" or "bundle" in profile:
            spec["env"] = {**(spec.get("env") or {}), "HERMES_HOME": "{home}/hermes"}
        if "bundle" in profile:
            spec["hermes_observer"] = True
    spec.update(model=profile["model"], timeout=profile["harness_timeout_seconds"])
    if "subscription" in profile:
        mode = "subscription"
    else:
        mode, spec["upstream"] = "direct", profile["base_url"]
    guest = Path(__file__).with_name("harness_guest.py").read_text(encoding="utf-8")
    return "python3", ["-I", "-c", guest, mode, json.dumps(spec)]


def parse(raw):
    """The guest result dict plus the harness stdout tail, or None when the container produced none."""
    lines = raw.decode("utf-8", "replace").splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(RESULT_PREFIX):
            try:
                result = json.loads(lines[index][len(RESULT_PREFIX):])
            except ValueError:
                return None
            if not isinstance(result, dict) or not isinstance(result.get("meter"), dict):
                return None
            result["tail"] = "\n".join(lines[:index])
            return result
    return None


def _json_lines(text):
    for line in text.splitlines():
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                yield value


def reported(agent, result):
    """Usage or cost the harness printed itself, when it does. Bounded; None when absent."""
    if agent == "mini-swe-agent":
        from . import mini_swe_agent
        mini = mini_swe_agent.parse(result["tail"].encode())
        return {"cost_usd": mini.get("cost"), "api_calls": mini.get("api_calls")} if mini else None
    acp = (result.get("acp") or {}).get("usage")
    if acp and isinstance(acp.get("cost"), dict) and acp["cost"].get("currency") == "USD":
        return {"cost_usd": acp["cost"].get("amount"), "context_tokens": acp.get("used")}
    found = None
    for event in _json_lines(result["tail"]):
        if agent == "freehand" and event.get("type") == "result":
            found = event.get("usage")
        elif agent != "freehand" and isinstance(event.get("usage"), dict):
            found = event["usage"]
    return found if isinstance(found, dict) and len(json.dumps(found)) <= 2000 else None


def outcome(agent, result):
    """'submitted', 'incomplete' (stopped on a limit, patch still checked) or 'failed'."""
    if result.get("error"):
        return "failed"
    if result.get("acp") is not None:
        if result["timed_out"]:
            return "incomplete"
        stop = result["acp"].get("stop_reason")
        return "submitted" if stop == "end_turn" else "incomplete" if stop in ("max_tokens", "max_turn_requests") else "failed"
    if agent == "mini-swe-agent":
        from . import mini_swe_agent
        mini = mini_swe_agent.parse(result["tail"].encode())
        if mini is None:
            return "incomplete" if result["timed_out"] else "failed"
        found = mini_swe_agent.outcome(mini)
        # A run that printed its submission and then hung past the limit did not finish cleanly.
        return "incomplete" if found == "submitted" and result["timed_out"] else found
    if result["timed_out"]:
        return "incomplete"
    return "submitted" if result["exit_code"] == 0 else "failed"


def evidence(agent, result):
    """Bounded text for the artifact body."""
    meter = result["meter"]
    lines = [f"{agent}: exit {result.get('exit_code')}{' (stopped at the time limit)' if result.get('timed_out') else ''}, "
             f"{result.get('wall_seconds')}s",
             f"Model calls: {meter['requests']} ({meter['errors']} failed), tokens in/out/cached: "
             f"{meter['prompt_tokens']}/{meter['completion_tokens']}/{meter['cached_tokens']}"]
    acp = result.get("acp")
    if acp:
        lines.append(f"ACP v{acp['protocol']}: stop {acp['stop_reason']}, tool calls {acp['tool_calls']}, permissions "
                     f"allowed {acp['permissions_allowed']} / denied {acp['permissions_denied']}")
    if agent == "mini-swe-agent":
        from . import mini_swe_agent
        mini = mini_swe_agent.parse(result["tail"].encode())
        if mini:
            lines.append(mini_swe_agent.evidence(mini))
    return "\n".join(lines)
