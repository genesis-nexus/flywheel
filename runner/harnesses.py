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
  meter   False when the harness talks to its own provider instead of the loopback shim, so the run
          reports no token meter rather than a meter of zeros

A profile's `opencode` settings can put OpenCode on its own GitHub Copilot provider instead of the
shim (`guest_mode` returns "native" for that profile). Nothing else changes: same image, same stage
cap, same patch collection and verifier. See docs/Coding-Profile.md.

Profile field "driver" picks how the harness is driven: "native" (default, the adapter's own headless
command above) or "acp" (the Agent Client Protocol over stdio, for the harnesses in ACP_COMMANDS). The
model endpoint, metering and subscription transport are identical in both, so the two can be compared.
"""
import json
from pathlib import Path
import re

HERMES = "hermes"
OPENCODE = "opencode"
CLAUDE = "claude"
NAMES = (HERMES, "mini-swe-agent", "pi", OPENCODE, "freehand", "goose", CLAUDE)
# The coding agent a profile runs when it does not name one. OpenCode is the default harness; Hermes stays
# selectable and is the benchmark control. Switching back is this one line.
DEFAULT_AGENT = OPENCODE
# OpenCode's own GitHub Copilot provider. The supported way in is one device login as the run user, whose
# credential store is kept on a volume the runner mounts read-only: OpenCode 1.19.6 reads
# <data>/opencode/auth.json, and <data> is $XDG_DATA_HOME/opencode, verified on the real binary. The env
# variable is the fallback for a container with no persistent home; a token is never written to an image or
# a generated config, and the runner forwards it by name only.
COPILOT_TOKEN_ENV = "COPILOT_GITHUB_TOKEN"
COPILOT_PROVIDER = "github-copilot"
COPILOT_AUTH_MOUNT = "/auth"
COPILOT_AUTH_FILE = "opencode/auth.json"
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
    if opencode_settings(profile)["provider"] == COPILOT_PROVIDER:
        return _opencode_copilot(profile)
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


def _opencode_copilot(profile):
    """OpenCode on its own GitHub Copilot provider, with no loopback shim in the path.

    GitHub supports Copilot subscriptions in OpenCode directly (changelog, 16 January 2026), so this is the
    sanctioned route rather than a wrapper. Sign-in is the ordinary device flow, done once as the run user;
    OpenCode persists the credential and every later run is non-interactive.

    The credential store is <data>/opencode/auth.json with <data> = $XDG_DATA_HOME/opencode (checked on
    opencode 1.19.6 with `opencode auth list` and `opencode debug paths`). The runner mounts the volume that
    holds it read-only at /auth, and this command copies it into the run's own data directory: a run never
    writes to the shared volume, so parallel runs cannot corrupt one store. Without a volume the run falls
    back to COPILOT_GITHUB_TOKEN, which the runner forwards by name from its own environment.

    OpenCode calls api.githubcopilot.com itself, so Flywheel cannot meter these runs: the spec reports no
    meter rather than a meter of zeros, and the container needs egress to the Copilot API and github.com.
    """
    settings = opencode_settings(profile)
    model = COPILOT_PROVIDER + "/{model}"
    config = {"$schema": "https://opencode.ai/config.json", "model": model}
    env = {"OPENCODE_CONFIG": "{home}/opencode/opencode.json", "OPENCODE_DISABLE_AUTOUPDATE": "1",
           "XDG_DATA_HOME": "{home}/opencode/data", "XDG_CONFIG_HOME": "{home}/opencode/config",
           "XDG_CACHE_HOME": "{home}/opencode/cache"}
    if settings.get("auth_volume"):
        # `sh` because the copy has to happen inside the container, in the home this run owns.
        command = ("set -e; mkdir -p \"$XDG_DATA_HOME/opencode\"; "
                   f"if [ -f {COPILOT_AUTH_MOUNT}/{COPILOT_AUTH_FILE} ]; then "
                   f"cp -f {COPILOT_AUTH_MOUNT}/{COPILOT_AUTH_FILE} \"$XDG_DATA_HOME/opencode/auth.json\"; "
                   'elif [ -z "$COPILOT_GITHUB_TOKEN" ]; then '
                   f'echo "opencode: no GitHub Copilot login in {COPILOT_AUTH_MOUNT}/{COPILOT_AUTH_FILE} and no '
                   'COPILOT_GITHUB_TOKEN. Run the one-time device login into the auth volume (see '
                   'docs/Coding-Profile.md)."; exit 78; fi; '
                   f'exec opencode run --auto --format json -m {model} "$1"')
        return dict(argv=["sh", "-c", command, "sh", "{task}"], env=env,
                    files={"{home}/opencode/opencode.json": _json(config)}, meter=False)
    return dict(argv=["opencode", "run", "--auto", "--format", "json", "-m", model, "{task}"], env=env,
                files={"{home}/opencode/opencode.json": _json(config)}, meter=False)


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


def _claude(profile):
    """Claude Code on the operator's own Claude plan.

    It reaches its provider directly instead of through the loopback shim, so it reports no token
    meter rather than a meter of zeros, `guest_mode` calls it native, and the profile has to name a
    network that can reach Anthropic. Auth is the plan token in the environment variable the
    profile names in `token_env`; the runner forwards that variable by name only, so the value never
    reaches the image, the run record or the telemetry log. `bypassPermissions` is deliberate: the
    agent has to run the repository's Python and Node tests to be comparable with the other
    harnesses, so it gets shell inside the container, which keeps its unprivileged user, its read-only root, its
    dropped capabilities and its lack of host mounts. `--model` carries the profile's model, so the run
    record names the model the harness was actually asked to use; `reasoning_effort` is refused in
    `validate` because it is applied by rewriting shim requests, which this harness never makes.
    """
    return dict(argv=["claude", "-p", "--output-format", "json", "--permission-mode", "bypassPermissions",
                      "--model", "{model}"],
                stdin="task", meter=False)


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
            HERMES: _hermes, CLAUDE: _claude}
# Default agent images. Build them with runner/images/<name>/Dockerfile and pin by digest.
IMAGES = {name: f"flywheel-{name}:local" for name in NAMES}


def opencode_settings(profile):
    """Normalized `opencode` settings: which model connection this profile's OpenCode uses.

    Absent settings mean the metered loopback shim, which is what every existing profile and the whole
    benchmark matrix use. Nothing is normalized or written back here; `validate` does that.
    """
    raw = profile.get(OPENCODE)
    settings = dict(raw) if isinstance(raw, dict) else {}
    settings.setdefault("provider", "flywheel")
    return settings


def native_copilot(profile):
    """The `opencode` settings when this profile runs OpenCode on its own Copilot provider, else None."""
    settings = opencode_settings(profile)
    return settings if settings["provider"] == COPILOT_PROVIDER else None


def native_claude(profile):
    """True when the harness is Claude Code, which calls its own provider and never uses the shim."""
    return profile.get("agent", DEFAULT_AGENT) == CLAUDE


def guest_mode(profile):
    """How the harness reaches the model: the desktop transport, a direct endpoint, or its own provider."""
    if native_copilot(profile) or native_claude(profile):
        return "native"
    return "subscription" if "subscription" in profile else "direct"


def uses_guest(profile):
    return profile.get("agent", DEFAULT_AGENT) != HERMES or bool(profile.get("metered")) or profile.get("driver") == "acp"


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
    if profile["agent"] == CLAUDE:
        # Claude Code calls api.anthropic.com itself, so a profile with no egress validates and then
        # fails inside the container as a generic agent failure. Refuse it here instead.
        if "subscription" in profile:
            raise CodingError("Claude Code authenticates with its own plan token (token_env), not a desktop subscription")
        if profile.get("network") in (None, "none"):
            raise CodingError("Claude Code calls its own provider, so it needs a container network that can reach it")
        if profile.get("reasoning_effort"):
            raise CodingError("reasoning_effort is applied by the loopback shim, which Claude Code never calls; leave it unset")
    _validate_opencode(profile, CodingError)
    timeout = profile.setdefault("harness_timeout_seconds", DEFAULT_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 30 <= timeout <= STAGE_SECONDS - 15:
        raise CodingError(f"harness_timeout_seconds must be a whole number from 30 to {STAGE_SECONDS - 15}")
    if profile["agent"] == "mini-swe-agent":
        from .mini_swe_agent import validate as validate_mini
        validate_mini(profile)
        if profile["mini"]["wall_time_limit_seconds"] >= timeout:
            raise CodingError("mini-swe-agent wall_time_limit_seconds must be below harness_timeout_seconds")
    return profile


def _validate_opencode(profile, error):
    """Check and normalize `opencode` settings: only its own GitHub Copilot provider is configurable."""
    if OPENCODE not in profile:
        return
    raw = profile[OPENCODE]
    if not isinstance(raw, dict):
        raise error("opencode settings must be an object")
    unknown = set(raw) - {"provider", "auth_volume", "token_env"}
    if unknown:
        raise error("Unknown opencode setting: " + ", ".join(sorted(unknown)))
    if raw.get("provider", COPILOT_PROVIDER) != COPILOT_PROVIDER:
        raise error(f"opencode.provider is {COPILOT_PROVIDER}; omit the block to keep the metered loopback shim")
    if profile["agent"] != OPENCODE:
        raise error(f"opencode settings need agent {OPENCODE}, not {profile['agent']}")
    if "subscription" in profile:
        raise error("The native Copilot provider carries its own login and needs egress; it is not a desktop subscription")
    if profile.get("network") in (None, "none"):
        raise error("The native Copilot provider needs a container network that can reach the Copilot API")
    settings = {"provider": COPILOT_PROVIDER}
    volume = raw.get("auth_volume")
    if volume is not None:
        # A volume name, or an absolute host path. No colon and no leading dash: this value becomes a mount.
        if not isinstance(volume, str) or not re.fullmatch(r"/?[A-Za-z0-9][A-Za-z0-9_./-]*", volume):
            raise error("opencode.auth_volume is a Docker volume name or an absolute host path")
        settings["auth_volume"] = volume
    token_env = raw.get("token_env")
    if token_env is not None:
        if not isinstance(token_env, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", token_env):
            raise error("Invalid Copilot token environment variable")
        settings["token_env"] = token_env
    if not (settings.get("auth_volume") or settings.get("token_env")):
        raise error("The native Copilot provider needs opencode.auth_volume (one device login, persisted) "
                    "or opencode.token_env (ephemeral container)")
    profile[OPENCODE] = settings


def command(profile):
    """Entrypoint and arguments of the agent container for a guest-run harness."""
    # A profile that skipped `validate` still has to launch: an unvalidated dict is the default agent.
    agent = profile.get("agent", DEFAULT_AGENT)
    spec = ADAPTERS[agent](profile)
    if profile.get("driver") == "acp":
        spec["argv"] = list(ACP_COMMANDS[agent])
        spec.update(driver="acp", stdin=None)
        spec["files"] = {**(spec.get("files") or {}), **ACP_FILES.get(agent, dict)()}
    if agent == HERMES:
        if profile.get("driver") == "acp" or "bundle" in profile:
            spec["env"] = {**(spec.get("env") or {}), "HERMES_HOME": "{home}/hermes"}
        if "bundle" in profile:
            spec["hermes_observer"] = True
    spec.update(model=profile["model"], timeout=profile.get("harness_timeout_seconds", DEFAULT_TIMEOUT))
    # The guest adds this to every completion it forwards. Absent from the profile, requests go out untouched.
    if profile.get("reasoning_effort"):
        spec["reasoning_effort"] = profile["reasoning_effort"]
    mode = guest_mode(profile)
    if mode == "direct":
        spec["upstream"] = profile["base_url"]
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
            if not isinstance(result, dict) or "meter" not in result:
                return None
            if result["meter"] is not None and not isinstance(result["meter"], dict):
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
    meter = result.get("meter")
    lines = [f"{agent}: exit {result.get('exit_code')}{' (stopped at the time limit)' if result.get('timed_out') else ''}, "
             f"{result.get('wall_seconds')}s"]
    if meter is None:
        lines.append("Model calls: not metered (the harness called its own provider)")
    else:
        lines.append(f"Model calls: {meter['requests']} ({meter['errors']} failed), tokens in/out/cached: "
                     f"{meter['prompt_tokens']}/{meter['completion_tokens']}/{meter['cached_tokens']}")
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
