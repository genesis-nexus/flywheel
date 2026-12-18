"""Set up a downloaded Flywheel from one command.

Takes a fresh archive from "I unzipped this" to a console that already has a Hermes worker, a
model connection, draft-pull-request publishing and a GitHub work source, so the first thing left
to do is label an issue.

    python3 scripts/setup.py --checkout ~/code/widgets --github-token "$GITHUB_TOKEN"

Every step says what it needs and stops with one sentence when something is missing. Run it again
after fixing a step: finished steps are skipped. `--check` prints the same steps and changes
nothing.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

if sys.version_info < (3, 12):
    sys.exit(
        "Flywheel needs Python 3.12 or newer. This is Python %d.%d.%d at %s.\n"
        "Run the same command with a newer interpreter, for example: python3.13 %s\n"
        "On macOS, run: brew install python"
        % (sys.version_info[0], sys.version_info[1], sys.version_info[2], sys.executable, sys.argv[0])
    )

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".flywheel"
sys.path.insert(0, str(ROOT))

from intake.connections import local_profile  # noqa: E402
from runner.console_service import (  # noqa: E402
    DEFAULT_HERMES_IMAGE, DEFAULT_MODEL_NETWORK, WORKER_KEY_ENV, default_engine,
)
from runner.hermes_coding import CodingError, validate_profile  # noqa: E402
from runner.publisher import discover_publisher  # noqa: E402
from runtime.private_files import write_private_json  # noqa: E402

USERS = [
    {"id": "developer", "role": "editor"},
    {"id": "reviewer", "role": "reviewer"},
    {"id": "operator", "role": "admin"},
]
ACCOUNT_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789_-"
STEPS = 7
CLONE_TIMEOUT = 900
IMAGE_TIMEOUT = 3600
NPM_TIMEOUT = 1800


class SetupError(Exception):
    """A step that cannot finish, with the one sentence that names the fix."""


def say(step, text):
    print(f"{step}/{STEPS} {text}", flush=True)


def note(text):
    print("      " + text, flush=True)


def run(command, **kwargs):
    return subprocess.run(command, text=True, **kwargs)


def stream(command, timeout, env=None, cwd=None):
    """Run a command, print what it says as it says it, and stop it if it takes too long.

    Capturing a long step and printing nothing turns every slow network into a freeze: the
    operator sees a step number and no reason. This shows the output and enforces a deadline.
    """
    process = subprocess.Popen(command, cwd=cwd, env=env, text=True, bufsize=1,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               start_new_session=True)
    lines = []

    def reader():
        for line in process.stdout:
            text = line.rstrip("\n")
            lines.append(text)
            print("      " + text, flush=True)

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        terminate(process)
        thread.join(5)
        raise SetupError(f"{command[0]} did not finish within {duration(timeout)}, so it was stopped") from None
    except KeyboardInterrupt:
        terminate(process)
        raise
    thread.join(5)
    return process.returncode, lines


def terminate(process):
    """Stop the command and anything it started, so an abandoned step leaves nothing running."""
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        process.kill()
    process.wait()


def duration(seconds):
    return f"{seconds // 60} minutes" if seconds >= 120 else f"{seconds} seconds"


CA_VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")


def use_ca_bundle(path):
    """Trust one CA bundle for every outbound client this command starts.

    A company laptop that inspects TLS presents its own root certificate, and nothing Flywheel
    does can verify it otherwise. Python's urllib reads SSL_CERT_FILE, node reads
    NODE_EXTRA_CA_CERTS, and the container registry client reads CURL_CA_BUNDLE, so one setting
    has to reach all three.
    """
    if not path:
        return
    bundle = Path(path).expanduser()
    if not bundle.is_file():
        raise SetupError(f"{bundle} is not a file. Pass --ca-bundle with your organization's root "
                         "certificate in PEM form, or omit it")
    for name in CA_VARIABLES:
        os.environ[name] = str(bundle)
    note(f"trusting the certificates in {bundle}")


def preflight(args):
    say(1, "Checking this machine")
    if not shutil.which("git"):
        raise SetupError("Install Git, then run this command again")
    engine = args.engine or default_engine()
    if not shutil.which(engine):
        raise SetupError("Install Docker or Podman and start it, then run this command again")
    if run([engine, "info"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        raise SetupError(f"Start {engine} and run this command again")
    note(f"{engine} is running")
    if args.model in ("chatgpt", "copilot") and not shutil.which("node"):
        raise SetupError("Install Node.js 20.19 or newer to connect a plan, "
                         "or pass --model endpoint with a model server URL")
    if args.model == "copilot":
        if not shutil.which("copilot"):
            raise SetupError("Install GitHub Copilot CLI with npm install -g @github/copilot, "
                             "then run this command again")
        version = run(["node", "-v"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.strip().lstrip("v")
        try:
            major, minor = (int(part) for part in version.split(".")[:2])
        except ValueError:
            major, minor = 0, 0
        if (major, minor) < (20, 19):
            raise SetupError("Install Node.js 20.19 or newer for the Copilot CLI, then run this command again")
        note("the Copilot CLI is installed")
    if shutil.disk_usage(ROOT).free < 4 * 1024**3:
        raise SetupError("Free at least 4 GB for the Hermes image, then run this command again")
    return engine


def clone_repository(repository, token):
    """Clone into the user's projects folder without putting the token in the URL or the config."""
    name = repository.split("/")[-1]
    path = (Path.home() / "flywheel-projects" / name).resolve()
    if (path / ".git").exists():
        note(f"using the checkout already at {path}")
        return path
    if path.exists() and any(path.iterdir()) and not (path / ".git").exists():
        raise SetupError(f"{path} already exists and is not a git checkout, usually left behind by an "
                         "interrupted clone. Remove it, or pass --checkout with the folder you want to use")
    if not token:
        raise SetupError("Pass --github-token so Flywheel can clone the repository, or clone it yourself "
                         "and pass --checkout with its folder")
    path.parent.mkdir(parents=True, exist_ok=True)
    askpass = path.parent / ".flywheel-clone-askpass"
    askpass.write_text('#!/bin/sh\ncase "$1" in *sername*) echo x-access-token ;; *) cat "$FLYWHEEL_CLONE_TOKEN" ;; esac\n',
                       encoding="utf-8")
    askpass.chmod(0o700)
    secrets = path.parent / ".flywheel-clone-token"
    secrets.write_text(token, encoding="utf-8")
    secrets.chmod(0o600)
    env = dict(os.environ, GIT_ASKPASS=str(askpass), GIT_TERMINAL_PROMPT="0",
               FLYWHEEL_CLONE_TOKEN=str(secrets))
    try:
        note(f"cloning {repository} into {path}")
        code, lines = stream(["git", "clone", f"https://github.com/{repository}.git", str(path)],
                             timeout=CLONE_TIMEOUT, env=env)
    except SetupError as error:
        raise SetupError(f"{error}. Check that this machine can reach github.com, or clone the "
                         f"repository yourself and pass --checkout with its folder") from None
    finally:
        askpass.unlink(missing_ok=True)
        secrets.unlink(missing_ok=True)
    if code:
        said = next((line for line in reversed(lines) if line.strip()), "")
        raise SetupError(f"Could not clone {repository}"
                         + (f": {said}" if said else "")
                         + ". Check that the token can read the repository (Contents read for a private "
                           "one), or clone it yourself and pass --checkout with its folder")
    return path


def read_checkout(args):
    say(2, "Reading the Git checkout")
    if not args.checkout and not args.repository:
        raise SetupError("Pass --repo owner/repository and Flywheel clones it, "
                         "or --checkout with a folder you already cloned")
    if not args.checkout:
        if args.check:
            note(f"would clone {args.repository} into {Path.home() / 'flywheel-projects' / args.repository.split('/')[-1]}")
            return None, args.repository, ""
        path = clone_repository(args.repository, args.github_token)
    else:
        path = Path(args.checkout).expanduser().resolve()
    if not (path / ".git").exists():
        raise SetupError(f"{path} is not a Git checkout. Clone the repository first, then pass its folder")
    head = run(["git", "-C", str(path), "rev-parse", "--verify", "HEAD^{commit}"],
               stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if head.returncode or len(head.stdout.strip()) != 40:
        raise SetupError(f"{path} has no commit. Check out a branch with a commit, then run this command again")
    repository = args.repository or ""
    if not repository:
        origin = run(["git", "-C", str(path), "config", "--get", "remote.origin.url"],
                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.strip()
        for prefix in ("https://github.com/", "ssh://git@github.com/", "git@github.com:"):
            if origin.startswith(prefix):
                repository = origin[len(prefix):].removesuffix(".git")
    if not repository:
        raise SetupError("Pass --repository owner/repository: this checkout has no GitHub origin")
    revision = head.stdout.strip()
    note(f"{repository} at {revision[:12]}")
    return path, repository, revision


COPILOT_SDK = ROOT / "desktop" / "copilot-cli"
LIST_SENTINEL = "__flywheel_list_models__"


def copilot_probe(model=""):
    """Start the launcher's Copilot bridge once and read what it says, then stop it."""
    connect = COPILOT_SDK / "connect.mjs"
    process = subprocess.Popen(["node", str(connect), *([model] if model else [])], cwd=COPILOT_SDK,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True)
    lines = []
    ready = threading.Event()

    def reader():
        for line in process.stdout:
            lines.append(line.strip())
            if line.strip() in ("ready", "install-runtime"):
                ready.set()

    threading.Thread(target=reader, daemon=True).start()
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if ready.wait(0.5) or process.poll() is not None:
            break
    process.terminate()
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
    return lines


def copilot_install():
    note("installing the Copilot SDK, about 465 MB; this happens once")
    code, _ = stream(["npm", "ci", "--include=optional", "--ignore-scripts", "--no-audit", "--no-fund"],
                     timeout=NPM_TIMEOUT, cwd=COPILOT_SDK)
    if code:
        raise SetupError("Could not install the Copilot SDK from npm. Check npm registry access, "
                         "then run this command again")


def copilot_sign_in(args):
    """Use the repository token when Copilot accepts it, otherwise a device code in this terminal."""
    if args.github_token:
        signed = run(["copilot", "login", "--with-token"], input=args.github_token,
                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if signed.returncode:
            reason = next((line.strip() for line in reversed(signed.stdout.splitlines()) if line.strip()), "")
            note("the repository token cannot sign in to Copilot"
                 + (": " + reason.removeprefix("Login failed: Error: ")[:160] if reason else ""))
    print("      Finish this sign-in in the browser, then this command continues on its own:", flush=True)
    if subprocess.run(["copilot", "login", "--device-code"]).returncode:
        raise SetupError("The Copilot sign-in did not finish. Run copilot login, "
                         "then run this command again")


def copilot_lines(args, model=""):
    """Probe the bridge, installing the SDK or signing in when it asks for one."""
    lines = copilot_probe(model)
    if "install-runtime" in lines:
        copilot_install()
        lines = copilot_probe(model)
    if any("Run copilot login" in line for line in lines):
        copilot_sign_in(args)
        lines = copilot_probe(model)
    return lines


def connected_model(lines):
    for line in lines:
        if line.startswith("Copilot CLI connected"):
            return line.split("\u00b7")[-1].strip()
    return ""


def offered_models(lines):
    """The models Copilot itself lists when it needs a choice, or when a name is not offered."""
    for line in lines:
        for marker in ("Available models:", "Choose one of:"):
            if marker in line:
                return [name.strip() for name in line.split(marker)[-1].split(",") if name.strip()]
    return []


def pick_model(offered, preferred):
    """Copilot names are case insensitive; return the account's spelling or stop with its list."""
    match = next((name for name in offered if name.lower() == preferred.lower()), "")
    if not match:
        raise SetupError(f"Copilot does not offer {preferred} on this account. It offers: "
                         + ", ".join(offered))
    return match


def copilot_list(args):
    """Print the models this account offers, as Copilot reports them."""
    lines = copilot_lines(args, LIST_SENTINEL)
    model = connected_model(lines)
    if model:
        print(model, flush=True)
        return
    offered = offered_models(lines)
    if not offered:
        detail = next((line for line in lines if line and line != "ready"), "")
        raise SetupError("Copilot listed no models" + (f": {detail}" if detail else "") +
                         ". Check Copilot access, then run this command again")
    print("\n".join(offered), flush=True)


def connect_copilot(args):
    preferred = args.copilot_model or args.model_id or ""
    lines = copilot_lines(args, preferred)
    offered = offered_models(lines)
    if preferred and offered and preferred not in offered:
        preferred = pick_model(offered, preferred)
        lines = copilot_lines(args, preferred)
    model = connected_model(lines)
    if not model and offered:
        if not preferred:
            print("      This account offers: " + ", ".join(offered), flush=True)
            chosen = input(f"      Model for this worker [{offered[0]}]: ").strip() or offered[0]
            preferred = pick_model(offered, chosen)
        model = preferred
    if not model:
        detail = next((line for line in lines if line and line != "ready"), "")
        raise SetupError("Copilot did not connect" + (f": {detail}" if detail else "") +
                         ". Run copilot login, then run this command again")
    note(f"GitHub Copilot is signed in and serves {model}")
    return dict(provider="copilot-cli", owner="developer"), model, None


def connect_model(args):
    """Return (subscription, model, bridge process). A model server needs no bridge."""
    say(3, "Connecting the model")
    if args.model == "endpoint":
        if not args.endpoint_url or not args.api_key:
            raise SetupError("Pass --endpoint-url and --api-key for a model server, "
                             "or use --model chatgpt or --model copilot")
        note(f"{args.model_id or 'default'} at {args.endpoint_url}")
        return None, args.model_id or "default", None
    if args.model == "copilot":
        return connect_copilot(args)
    account = args.account
    if not account or any(char not in ACCOUNT_CHARS for char in account):
        raise SetupError("Use a short account name for --account: letters, digits, _ and -")
    headless = ROOT / "desktop" / "subscriptions" / "headless.js"
    if not headless.is_file():
        raise SetupError("This archive has no ChatGPT bridge. Pass --model endpoint with a model server")
    started = run(["node", str(headless), "start", account], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    link = next((line.strip() for line in started.stdout.splitlines() if line.strip().startswith("http")), "")
    if started.returncode or not link:
        raise SetupError("The ChatGPT sign-in did not start. Run this command again")
    print(flush=True)
    print("      Open this link in a private window on any device, sign in and approve plan usage:", flush=True)
    print("      " + link, flush=True)
    print("      The page then fails to load. Copy its whole address-bar URL and paste it here.", flush=True)
    pasted = input("      Paste the URL: ").strip()
    if not pasted:
        raise SetupError("No URL was pasted, so the ChatGPT sign-in is unfinished. Run this command again")
    finished = run(["node", str(headless), "finish", account], input=pasted,
                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if finished.returncode:
        raise SetupError("The pasted URL was not accepted. Run this command again and copy the whole address")
    listing = run(["node", str(headless), "status", account], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    models = [line.strip() for line in listing.stdout.splitlines()
              if line.strip() and not line.startswith(("http", "error"))]
    model = next((name for name in models if "codex" in name.lower()), models[0] if models else "")
    if not model:
        raise SetupError("That account listed no models. Check its plan and run this command again")
    bridge = subprocess.Popen(["node", str(headless), "serve", account, model],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    note(f"account {account} is serving {model}")
    return dict(provider="chatgpt", owner="developer", account=account), model, bridge


# The install path still pins Hermes: its image is published on Docker Hub, while the OpenCode image is built
# from runner/images/opencode. The engine's default agent is OpenCode (runner/harnesses.DEFAULT_AGENT); switch
# this once that image is published.
INSTALL_AGENT = "hermes"


def write_profile(args, engine, path, repository, revision, subscription, model):
    say(4, "Writing the Hermes worker")
    settings = {
        "repository": repository, "checkout": str(path), "revision": revision,
        "container_engine": engine, "hermes_image": DEFAULT_HERMES_IMAGE,
        "verifier_image": DEFAULT_HERMES_IMAGE,
        # A plan connection reaches the model through the host bridge, so the worker runs with
        # no network at all. Only a model server needs a network to reach.
        "network": "none" if subscription else DEFAULT_MODEL_NETWORK,
        "verification": "patch", "check": "", "agent": INSTALL_AGENT, "model": model,
    }
    if subscription:
        settings["subscription"] = subscription
    else:
        settings.update(base_url=args.endpoint_url, key_env=WORKER_KEY_ENV)
    try:
        settings = validate_profile(settings, STATE)
    except (CodingError, ValueError, OSError) as error:
        raise SetupError(str(error)) from None
    if not subscription:
        settings["api_key"] = args.api_key
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_json(STATE / "hermes-worker.json", settings)
    note(f"worker saved to {STATE / 'hermes-worker.json'}")
    return settings


def prepare_engine(engine, settings):
    say(5, "Preparing the Hermes image")
    image = settings["hermes_image"]
    if run([engine, "image", "inspect", image], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        note("downloading the Hermes image, about 1.2 GB; this is the longest step")
        code, lines = stream([engine, "pull", image], timeout=IMAGE_TIMEOUT)
        if code or run([engine, "image", "inspect", image],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            tail = lines[-1] if lines else ""
            raise SetupError("Could not download the Hermes image from Docker Hub. Check registry access"
                             + (f" ({tail})" if tail else "") + ", then run this command again")
    network = settings["network"]
    missing = run([engine, "network", "inspect", network],
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    if network == DEFAULT_MODEL_NETWORK and missing:
        if run([engine, "network", "create", "--driver", "bridge", network],
               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
            raise SetupError(f"Could not create the {network} network in {engine}. Run this command again")
    note("Hermes image and model network are ready")


def write_publisher(args, repository):
    say(6, "Connecting GitHub draft pull requests")
    if not args.github_token:
        raise SetupError("Pass --github-token with a token that can write contents and pull requests "
                         "on this repository, or pass --no-publish")
    from_environment = args.github_token in (os.environ.get("GITHUB_TOKEN"), os.environ.get("GH_TOKEN"))
    note(f"using the GitHub token from {'the environment' if from_environment else '--github-token'}")
    try:
        saved = discover_publisher(repository, {"auth_method": "pat", "pat": args.github_token}, {})
    except (ValueError, OSError) as error:
        raise SetupError(str(error)) from None
    except Exception as error:  # RemoteError and the GitHub client's own failures
        raise SetupError(str(error) or "GitHub refused the token for this repository") from None
    workspace_id = hashlib.sha256(os.fsencode(STATE.resolve())).hexdigest()
    target = Path.home() / ".flywheel" / "publishers" / (workspace_id + ".json")
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private_json(target, saved)
    note(f"draft pull requests target {saved.get('base_branch', 'the default branch')}")
    return saved


def write_intake(args, repository):
    say(7, "Connecting GitHub work intake")
    key = "github-" + repository.replace("/", "-").replace(".", "-").lower()
    try:
        profile = local_profile("developer", {"provider": "github", "auth_method": "pat", "name": "GitHub",
                                              "token": args.github_token, "repositories": repository,
                                              "audience": [args.reviewer]},
                                USERS, {})
    except (ValueError, OSError) as error:
        raise SetupError(str(error)) from None
    file = STATE / "intake-credentials.json"
    existing = {}
    if file.is_file():
        try:
            existing = json.loads(file.read_text(encoding="utf-8"))
        except ValueError:
            existing = {}
    existing[key] = profile
    write_private_json(file, existing)
    note(f"connection {key} covers {repository}")
    return key


def console_link(console):
    for _ in range(1200):
        line = console.stdout.readline()
        if not line:
            break
        print("      " + line.rstrip(), flush=True)
        if line.startswith("Local developer"):
            return line.split()[2]
        if "already in use" in line:
            raise SetupError(line.strip())
    raise SetupError("The console did not start. Fix the message above and run this command again")


def api(url, token, body=None):
    request = Request(url, method="POST" if body is not None else "GET",
                      data=json.dumps(body).encode() if body is not None else None,
                      headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=60) as response:
            return json.loads(response.read() or b"{}")
    except HTTPError as error:
        payload = error.read() or b"{}"
        try:
            message = json.loads(payload).get("error", "")
        except ValueError:
            message = ""
        raise SetupError(message or f"The console refused the request (HTTP {error.code})") from None
    except URLError as error:
        raise SetupError(f"The console stopped answering: {error.reason}") from None


def enable_source(link, connection, args):
    token = link.split("token=")[-1]
    origin = link.split("#")[0].rstrip("/")
    state = api(origin + "/api/intake/state", token)
    for source in state.get("sources", []):
        if source["spec"].get("family") == "github-issue-to-pr":
            note("the GitHub work source already exists")
            return source["id"], token, origin
    created = api(origin + "/api/intake/create", token, {
        "kind": "issue_to_pr", "reviewer": args.reviewer, "target": "local", "ready": args.label,
        "connection": connection, "automatic": not args.manual, "minutes": 15, "max_in_flight": 1,
    })
    state = api(origin + "/api/intake/state", token)
    source = next(item for item in state["sources"] if item["id"] == created["id"])
    if not source["enabled"]:
        api(origin + "/api/intake/toggle", token, {"source": created["id"]})
    note(f"issues labelled {args.label} now become draft pull requests")
    return created["id"], token, origin


def stop(console):
    """Ask the launcher to stop so it takes its own services down with it."""
    if console.poll() is not None:
        return
    print("\nStopping the console", flush=True)
    try:
        group = os.getpgid(console.pid)
    except ProcessLookupError:
        return
    for sig, wait in ((signal.SIGINT, 20), (signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(group, sig)
        except ProcessLookupError:
            return
        try:
            console.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checkout", help="Folder of a Git repository you already cloned")
    parser.add_argument("--repo", "--repository", dest="repository", metavar="OWNER/REPOSITORY",
                        help="GitHub repository to clone into ~/flywheel-projects when --checkout is not given")
    parser.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
                        help="GitHub token with contents and pull requests write access")
    parser.add_argument("--model", choices=["chatgpt", "copilot", "endpoint"], default="chatgpt",
                        help="Connect a ChatGPT plan, a GitHub Copilot seat, or a model server you run yourself")
    parser.add_argument("--account", default="main", help="Short name for the ChatGPT account")
    parser.add_argument("--endpoint-url", help="OpenAI-compatible base URL for --model endpoint")
    parser.add_argument("--api-key", help="API key for --model endpoint")
    parser.add_argument("--model-id", help="Model name to send to --model endpoint")
    parser.add_argument("--list-models", action="store_true",
                        help="Print the models this Copilot account offers, then stop")
    parser.add_argument("--copilot-model", metavar="NAME",
                        help="Model for --model copilot, exactly as Copilot names it (for example auto). "
                             "Omit to let Copilot choose")
    parser.add_argument("--engine", choices=["docker", "podman"], help="Container engine to use")
    parser.add_argument("--ca-bundle", default=os.environ.get("FLYWHEEL_CA_BUNDLE"), metavar="PATH",
                        help="PEM bundle to trust for GitHub, the model bridge and the image registry, "
                             "for a network that inspects TLS")
    parser.add_argument("--label", default="flywheel-ready", help="Issue label that starts a run")
    parser.add_argument("--reviewer", default="reviewer", help="Flywheel user who reviews the draft")
    parser.add_argument("--manual", action="store_true", help="Wait for inbox review instead of starting runs")
    parser.add_argument("--no-publish", action="store_true", help="Configure the worker only")
    parser.add_argument("--check", action="store_true", help="Print the steps and change nothing")
    parser.add_argument("--configure-only", action="store_true",
                        help="Write the settings and stop instead of starting the console")
    parser.add_argument("--local-port", type=int, default=7401, help="Console port for the local workspace")
    parser.add_argument("--hub-port", type=int, default=7400, help="Console port for the central workspace")
    args = parser.parse_args()
    try:
        use_ca_bundle(args.ca_bundle)
        if args.list_models:
            if not shutil.which("node") or not shutil.which("copilot"):
                raise SetupError("Install Node.js 20.19 or newer and the Copilot CLI "
                                 "(npm install -g @github/copilot), then run this command again")
            copilot_list(args)
            return 0
        engine = preflight(args)
        path, repository, revision = read_checkout(args)
        if args.check:
            say(3, f"Would connect {args.model} and read the model it serves")
            say(4, f"Would write the Hermes worker for {repository} at {revision[:12]}" if revision
                else f"Would write the Hermes worker for {repository}")
            say(5, "Would download the Hermes image and create the model network")
            say(6, "Would connect GitHub draft pull requests" if not args.no_publish else "Publishing skipped")
            say(7, "Would enable a GitHub work source" if not args.no_publish else "Intake skipped")
            print("\nThese steps can run. Drop --check to apply them.", flush=True)
            return 0
        subscription, model, bridge = connect_model(args)
        settings = write_profile(args, engine, path, repository, revision, subscription, model)
        prepare_engine(engine, settings)
        publisher = None if args.no_publish else write_publisher(args, repository)
        connection = None if args.no_publish else write_intake(args, repository)
        if args.configure_only:
            start = "./run.sh" + (" --copilot-cli " + settings["model"]
                                  if settings.get("subscription", {}).get("provider") == "copilot-cli" else "")
            print(f"\nConfigured. Start the console with {start}, then label an issue "
                  f"{args.label} in GitHub.", flush=True)
            return 0
        print("Starting the console", flush=True)
        command = [sys.executable, str(ROOT / "scripts" / "dev.py"),
                   "--local-port", str(args.local_port), "--hub-port", str(args.hub_port)]
        if settings.get("subscription", {}).get("provider") == "copilot-cli":
            command += ["--copilot-cli", settings["model"]]
        console = subprocess.Popen(command,
                                   cwd=ROOT, env=os.environ.copy(), stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, start_new_session=True)
        try:
            link = console_link(console)
            if publisher and connection:
                source, token, origin = enable_source(link, connection, args)
                api(origin + "/api/intake/pull", token, {"source": source})
            print(flush=True)
            print(f"Ready. Open the Local developer link above and label an issue {args.label} "
                  "in GitHub; the run appears on the task board.", flush=True)
            print("Ctrl+C stops the console.", flush=True)
            return console.wait()
        finally:
            stop(console)
            if bridge is not None:
                bridge.terminate()
    except SetupError as error:
        print(f"\nSetup stopped: {error}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        return 1


if __name__ == "__main__":
    sys.exit(main())
