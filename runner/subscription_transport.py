"""Forward only model completions from one Docker/Podman process to the desktop."""
import base64
import http.client
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
import uuid


ACCOUNT = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")


def connection(provider, account=None):
    if provider not in ("chatgpt", "copilot", "copilot-cli"):
        raise ValueError("Unknown desktop provider")
    # The same override the bridge reads, so the worker and the bridge agree on one directory.
    root = Path(os.environ.get("FLYWHEEL_SUBSCRIPTIONS_DIR") or Path.home() / ".flywheel-subscriptions")
    if account is None:
        path = root / (provider + ".json")
        chain = [(path.parent, stat.S_ISDIR), (path, stat.S_ISREG)]
    else:
        # One bridge and one credential per account: .flywheel-subscriptions/accounts/<account>/<provider>.json
        if not ACCOUNT.fullmatch(account):
            raise ValueError("Unknown subscription account")
        path = root / "accounts" / account / (provider + ".json")
        chain = [(root, stat.S_ISDIR), (root / "accounts", stat.S_ISDIR), (path.parent, stat.S_ISDIR), (path, stat.S_ISREG)]
    for entry, kind in chain:
        st = entry.lstat()
        if not kind(st.st_mode) or (os.name == "posix" and (st.st_uid != os.getuid() or st.st_mode & 0o077)):
            raise ValueError("The model connection must be private to the worker's OS account")
    if path.stat().st_size > 1024:
        raise ValueError("Invalid local connection")
    record = json.loads(path.read_bytes())
    if not (type(record.get("port")) is int and 0 < record["port"] < 65536
            and re.fullmatch(r"[a-f0-9]{64}", record.get("token", ""))):
        raise ValueError("Invalid local connection")
    return record


def patience(data):
    """Seconds to wait for a completion. Deep reasoning can think for minutes, and the bridge allows it 600."""
    try:
        effort = json.loads(data).get("reasoning_effort")
    except (ValueError, AttributeError):
        effort = None
    return 620 if isinstance(effort, str) and effort.strip().lower() in ("high", "xhigh", "max") else 155


def desktop(record, method, path, data=None, *, status_file=None):
    # Never follow redirects, proxy settings, or worker-supplied addresses.
    conn = http.client.HTTPConnection("127.0.0.1", record["port"], timeout=3 if data is None else patience(data))
    try:
        conn.request(method, path, data, {"Content-Type": "application/json", "Authorization": "Bearer " + record["token"]})
        response = conn.getresponse()
        if status_file is not None:
            # Capture the status even if reading the response body later fails.
            try:
                pending = status_file.with_suffix(".tmp")
                pending.write_bytes(str(response.status).encode("ascii"))
                pending.replace(status_file)
            except OSError:
                pass  # Failure diagnostics should not interrupt a completion.
        payload = response.read(2 * 1024 * 1024 + 1)
        if len(payload) > 2 * 1024 * 1024:
            raise ValueError("Model response exceeded limit")
        mime = "text/event-stream" if response.getheader("Content-Type") == "text/event-stream" else "application/json"
        return response.status, mime, payload
    finally:
        conn.close()


def _number(value):
    """A finite int or float, accepting one written as a string; None for anything else (bools included)."""
    try:
        value = float(value) if isinstance(value, str) else value
        return value if type(value) in (int, float) and math.isfinite(value) else None
    except (ValueError, OverflowError):
        return None


def reset_hint(payload):
    """(retry_after_seconds, reset_at) from the bridge's completion error body, each None when absent or unusable.

    The bridge adds both fields to {"error": {...}} next to the unchanged message. An older bridge, a stream or
    any other body gives (None, None), so the caller falls back to the profile cooldown."""
    try:
        error = json.loads(payload)["error"]
        return _number(error.get("retry_after_seconds")), _number(error.get("reset_at"))
    except (ValueError, TypeError, KeyError, AttributeError):
        return None, None


def reset_window(payload, now=None):
    """Seconds until the provider said the account resets: retry_after_seconds, else reset_at counted from now."""
    retry_after, reset_at = reset_hint(payload)
    if retry_after is not None:
        return retry_after
    if reset_at is not None:
        return round(reset_at - (time.time() if now is None else now))
    return None


PROBE_PROMPT = "Reply with the single word: ok"


def probe(provider, account, model):
    """Ask the account's bridge for one tiny completion and return the HTTP status. It never touches the account
    pool: what the status means is the caller's decision."""
    data = json.dumps({"model": model, "messages": [{"role": "user", "content": PROBE_PROMPT}]}).encode()
    return desktop(connection(provider, account), "POST", "/" + provider + "/v1/chat/completions", data)[0]


def selected_model(provider, account=None):
    status, _, payload = desktop(connection(provider, account), "GET", "/" + provider + "/status")
    model = json.loads(payload).get("model") if status == 200 else None
    if not isinstance(model, str) or not model.strip() or len(model) > 256:
        raise ValueError("Connect a subscription model in the desktop extension")
    return model


def check_connection(provider, model, account=None):
    if selected_model(provider, account) != model:
        raise ValueError("Connect the model selected in the coding profile")


def run(provider, model, command, account=None, pooled=False, cooldown=None, *, status_file=None):
    record = connection(provider, account)
    prompt = sys.stdin.buffer.read(512 * 1024 + 1)
    if len(prompt) > 512 * 1024:
        raise ValueError("Run prompt exceeded limit")
    failures = 0  # consecutive non-2xx responses on this account in this run
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        try:
            child.stdin.write(base64.b64encode(prompt) + b"\n")
            child.stdin.flush()
            while True:
                line = child.stdout.readline(3 * 1024 * 1024)
                if not line.endswith(b"\n"):
                    raise ValueError("Incomplete model transport frame")
                frame = json.loads(line)
                data = base64.b64decode(frame["data"], validate=True)
                if frame["kind"] == "result":
                    if len(data) > 24001:
                        raise ValueError("Result exceeded limit")
                    sys.stdout.buffer.write(data)
                    return 0 if frame["status"] == 0 else 1
                if frame["kind"] != "completion" or len(data) > 2 * 1024 * 1024 or json.loads(data).get("model") != model:
                    raise ValueError("Unexpected subscription request or model")
                status, mime, payload = desktop(record, "POST", "/" + provider + "/v1/chat/completions", data,
                                                status_file=status_file)
                failures = 0 if 200 <= status < 300 else failures + 1
                window = None if 200 <= status < 300 else reset_window(payload)
                # 503 is here because the bridge sends a ChatGPT plan limit as 503 when the code means
                # "unavailable" (429 for the usage-limit code). Other 5xx are left out on purpose: a bridge
                # that is only restarting should not bench every seat behind it.
                if pooled and (status in (401, 403, 429, 503) or failures >= 3):
                    failures = 0  # rested now: three more failures in a row are needed to rest it again
                    try:
                        from .account_pool import Pool, AccountsUnavailable
                    except ImportError:  # run as a script by the worker command
                        from account_pool import Pool, AccountsUnavailable
                    try:
                        # The profile's own cooldown, not the default.
                        Pool(cooldown_minutes=45 if cooldown is None else cooldown).rest(account, status,
                                                                                         reset_seconds=window)
                    except AccountsUnavailable:
                        pass  # a broken pool state stops later runs from starting; this reply still goes back
                event = {
                    "id": uuid.uuid4().hex, "kind": "subscription", "name": provider, "account": account,
                    "status": "ok" if 200 <= status < 300 else "error", "http_status": status,
                }
                if window is not None and window > 0:
                    event["retry_after_seconds"] = window  # as the provider sent it, before the pool's clamp
                print("FW_EVENT " + json.dumps(event), file=sys.stderr, flush=True)
                answer = {"status":status, "mime":mime, "data":base64.b64encode(payload).decode("ascii")}
                child.stdin.write(json.dumps(answer).encode() + b"\n")
                child.stdin.flush()
        finally:
            child.stdin.close()
            if child.poll() is None:
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()


if __name__ == "__main__":
    try:
        args = sys.argv[1:]
        account, pooled, cooldown, status_file = None, False, None, None
        while args and args[0].startswith("--"):
            if args[0].startswith("--account="):
                account = args[0].split("=", 1)[1]
            elif args[0].startswith("--status-file="):
                status_file = Path(args[0].split("=", 1)[1])
            elif args[0] == "--pooled":
                pooled = True
            elif args[0].startswith("--cooldown="):
                cooldown = float(args[0].split("=", 1)[1])
                if not 0 <= cooldown <= 1440:
                    raise ValueError("Invalid cooldown")
            else:
                raise ValueError("Unknown option")
            args = args[1:]
        sys.exit(run(args[0], args[1], args[2:], account, pooled, cooldown, status_file=status_file))
    except (OSError, ValueError, KeyError, http.client.HTTPException):
        sys.exit("Subscription unavailable. Check the desktop connection, model and plan allowance.")
