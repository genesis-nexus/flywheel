"""Connect a leased personal worker to its owner's desktop model connection."""
import json
from pathlib import Path
import re
import sys
import time

from intake.store import db
from .sessions import lease_matches


PROVIDERS = {"chatgpt": "ChatGPT plan", "copilot": "GitHub Copilot (VS Code)", "copilot-cli":"GitHub Copilot CLI"}


def configure(profile):
    sub = profile.get("subscription")
    if not isinstance(sub, dict) or not {"provider", "owner"} <= set(sub) <= {
            "provider", "owner", "account", "accounts", "cooldown_minutes", "max_wait_minutes"}:
        raise ValueError("A subscription needs a provider and a Flywheel owner")
    if sub["provider"] not in PROVIDERS:
        raise ValueError("Choose chatgpt, copilot or copilot-cli. Use Claude Code interactively for a personal Claude plan.")
    if not isinstance(sub["owner"], str) or not re.fullmatch(r"[\w.@-]{1,128}", sub["owner"]):
        raise ValueError("Choose the local Flywheel worker owner")
    if "account" in sub and not (sub["provider"] == "chatgpt" and isinstance(sub["account"], str)
                                 and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", sub["account"])):
        raise ValueError("A subscription account is a short name (a-z, 0-9, _ -) and is available for chatgpt")
    if "accounts" in sub:
        names = sub["accounts"]
        # Check each element's type before comparing them: an element like {} cannot be hashed.
        if ("account" in sub or sub["provider"] != "chatgpt" or not isinstance(names, list) or not names
                or not all(isinstance(n, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", n) for n in names)
                or len(set(names)) != len(names)):
            raise ValueError("subscription.accounts is a list of distinct short account names for chatgpt, without account")
    for key in ("cooldown_minutes", "max_wait_minutes"):
        if key in sub and (type(sub[key]) not in (int, float) or not 0 <= sub[key] <= 1440 or "accounts" not in sub):
            raise ValueError(f"subscription.{key} is a number of minutes and needs accounts")
    if any(k in profile for k in ("key_env", "base_url")) or profile.get("network", "none") != "none":
        raise ValueError("A personal subscription uses only its desktop connection and the offline network")
    profile.update(network="none", base_url="subscription://" + sub["provider"])


def authorize(path, profile, job, route):
    sub = profile.get("subscription")
    if not sub:
        return
    if not path:
        raise ValueError("A subscription worker requires its authoritative run database")
    with db(path, write=False) as conn:
        row = conn.execute("SELECT snapshot FROM runs WHERE id=?", (job["run_id"],)).fetchone()
    run = json.loads(row[0]) if row else {}
    lease = run.get("lease") or {}
    if (run.get("owner") != sub["owner"] or run.get("target") != "local/" + sub["owner"]
            or run.get("template_id") != route or job.get("adapter") != route
            or run.get("status") != "running" or run.get("attempt") != job.get("attempt")
            or not lease_matches(lease.get("id"), job.get("lease_id"))
            or lease.get("expires_at", 0) <= time.time()):
        raise ValueError("This subscription is available only to its owner's active local workflow")


def hermes_command(profile, flags):
    args = ["chat", "--quiet", *flags, "--query-file", "-", "--toolsets", profile.get("toolsets","file"),
            "--provider", "custom", "--model", profile["model"]]
    if "subscription" in profile:
        guest = Path(__file__).with_name("subscription_guest.py").read_text(encoding="utf-8")
        command = ["python3", "-I", "-c", guest, *args]
    else:
        command = ["hermes", *args, "--base-url", profile["base_url"]]
    if "bundle" in profile:
        # Hermes state lives in the writable container tmpfs. The source bundle is read-only.
        setup = ('set -eu; mkdir -p "$HERMES_HOME"; '
                 'cp -R /opt/flywheel-extensions/skills "$HERMES_HOME/"; '
                 'ln -s /opt/flywheel-extensions/plugins "$HERMES_HOME/plugins"; '
                 'cp /opt/flywheel-extensions/config.yaml "$HERMES_HOME/config.yaml"; exec "$@"')
        command = ["sh","-c",setup,"flywheel",*command]
    return command[0], command[1:]


def worker_command(profile, command):
    if "subscription" not in profile:
        return command
    account = profile["subscription"].get("account")
    return [sys.executable, str(Path(__file__).with_name("subscription_transport.py")),
            *(["--account=" + account] if account else []),
            *(["--pooled"] + (["--cooldown=" + str(profile["subscription"]["cooldown_minutes"])]
                              if "cooldown_minutes" in profile["subscription"] else [])
              if profile["subscription"].get("pooled") else []),
            profile["subscription"]["provider"], profile["model"], *command]
