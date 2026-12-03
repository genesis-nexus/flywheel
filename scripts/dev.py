"""Start a persistent two-process development workspace. Python 3.9+, standard library."""

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import socket
import threading
import sys
import time
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".flywheel"


def private_json(path, value):
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(value, out, indent=2)
    os.replace(tmp, path)


def resolve_hermes(runtimes, mode, model, overrides):
    if "hermes" not in runtimes:
        if mode or model:
            raise ValueError("Hermes options require --runtime hermes")
        return None
    if mode == "gateway" and model:
        raise ValueError("--hermes-model is a CLI override. Configure gateway models with --adapters.")
    if mode == "cli" or model:
        return "cli"
    if "hermes" in overrides:
        if mode == "gateway" and overrides["hermes"].get("type") != "openai":
            raise ValueError("Hermes gateway mode requires an OpenAI-compatible registry entry")
        return "registry"
    if os.environ.get("HERMES_API_SERVER_KEY"):
        return "gateway"
    if mode == "gateway":
        raise ValueError("Set HERMES_API_SERVER_KEY for gateway mode or use --hermes-mode cli")
    return "cli"


def main():
    global STATE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--with-browser",
        action="store_true",
        help="Start the included Playwright fixture adapter",
    )
    parser.add_argument(
        "--adapters",
        type=Path,
        help="Merge trusted adapter definitions into the development registry",
    )
    parser.add_argument("--runtime", action="append", default=[], choices=["hermes", "pi", "opencode"],
                        help="Enable an installed agent runtime (repeatable)")
    parser.add_argument(
        "--hermes-mode", choices=["cli", "gateway"],
        help="Use local Hermes CLI settings or a running Hermes API gateway",
    )
    parser.add_argument(
        "--hermes-model", help="Override the configured Hermes CLI model for this worker",
    )
    parser.add_argument("--hermes-coding", type=Path, metavar="PROFILE",
                        help="Enable the sandboxed Hermes coding workflow for one pinned repository")
    parser.add_argument("--subscription", choices=["chatgpt", "copilot"],
                        help="Use the model connected in VS Code on the owner's local coding worker")
    parser.add_argument("--github-publisher", type=Path, metavar="PROFILE",
                        help="Enable draft publication using a scoped GitHub App")
    parser.add_argument("--bin", type=Path, help="Use an existing flywheel binary")
    parser.add_argument("--hub-port", type=int, default=7400)
    parser.add_argument("--local-port", type=int, default=7401)
    parser.add_argument("--adapter-port", type=int, default=7410)
    parser.add_argument("--intake-connections", type=Path,
                        help="Operator-owned JSON profiles for Jira, QMetry and GitHub")
    parser.add_argument("--corporate",type=Path,help="Corporate workspace, identity and organization profiles")
    args = parser.parse_args()
    deployment=None
    if args.corporate:
        if not args.hermes_coding or not args.github_publisher:
            parser.error("--corporate requires the Hermes coding and publisher profiles")
        deployment=json.loads(args.corporate.read_text())
        STATE=(args.corporate.resolve().parent/deployment["state_dir"]).resolve()
        if STATE.is_relative_to(ROOT):
            parser.error("Choose a dedicated corporate state directory outside the code checkout")
    if args.github_publisher and not args.hermes_coding:
        parser.error("--github-publisher requires --hermes-coding")
    if args.subscription and not args.hermes_coding:
        parser.error("--subscription requires --hermes-coding PROFILE")
    coding_profile = personal = None
    runtimes = list(dict.fromkeys(args.runtime))
    overrides = json.loads(args.adapters.read_text()) if args.adapters else {}
    try:
        hermes_mode = resolve_hermes(runtimes, args.hermes_mode, args.hermes_model, overrides)
    except ValueError as error:
        parser.error(str(error))
    shim_routes = [r for r in runtimes if r in ("pi", "opencode")]
    if hermes_mode == "cli":
        shim_routes.append("hermes")
    for runtime in shim_routes:
        if not shutil.which(runtime):
            parser.error(f"Install {runtime} on PATH and configure its model before enabling it")
    profiles = json.loads(args.intake_connections.read_text()) if args.intake_connections else {}
    sys.path.insert(0,str(ROOT))
    from intake.service import Intake
    from intake.gateway import gateway
    if args.with_browser:
        try:
            import playwright.sync_api  # noqa: F401
        except ImportError:
            parser.error(
                "Install Playwright with python -m pip install playwright, then python -m playwright install chromium"
            )
    if args.bin:
        binary = args.bin.resolve()
    else:
        if not shutil.which("cargo"):
            parser.error("Install Rust 1.90 or newer with Cargo, or supply --bin")
        subprocess.run(
            ["cargo", "build", "--locked", "-p", "flywheel"], cwd=ROOT, check=True
        )
        build_dir = Path(os.environ.get("CARGO_TARGET_DIR", ROOT / "target"))
        binary = (
            ROOT
            / build_dir
            / "debug"
            / ("flywheel.exe" if os.name == "nt" else "flywheel")
        ).resolve()
    STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
    keys = STATE / "dev-credentials.json"
    if not keys.exists():
        private_json(
            keys,
            {
                k: secrets.token_urlsafe(32)
                for k in [
                    "developer",
                    "reviewer",
                    "viewer",
                    "operator",
                    "runner",
                    "shim",
                ]
            },
        )
    creds = json.loads(keys.read_text())
    registry = {"demo": {"type": "demo"}}
    runtime_defaults = json.loads((ROOT / "examples/adapters.json").read_text())
    for runtime in runtimes:
        registry[runtime] = runtime_defaults[runtime].copy()
        if runtime in shim_routes:
            registry[runtime]["endpoint"] = f"http://127.0.0.1:{args.adapter_port}/{runtime}"
    registry.update(overrides)
    if "hermes" in shim_routes:
        registry["hermes"] = {
            "type": "http",
            "endpoint": f"http://127.0.0.1:{args.adapter_port}/hermes",
            "charge_cents": registry["hermes"]["charge_cents"],
            "key_env": "FLYWHEEL_SHIM_TOKEN",
        }
    if args.hermes_coding:
        from runner.hermes_coding import load_profile
        local_owner = deployment.get("local_worker_owner") if deployment else "developer"
        if args.subscription:
            from http.client import HTTPException
            from runner.subscription_transport import selected_model
            if not local_owner:
                parser.error("Configure a local worker owner before connecting their subscription")
            try:
                personal = (args.subscription, local_owner, selected_model(args.subscription))
            except (OSError, ValueError, HTTPException):
                parser.error("Connect the selected plan with Flywheel: Connect a model subscription in VS Code")
        coding_profile = load_profile(args.hermes_coding, personal)
        sub = coding_profile.get("subscription")
        if sub and sub["owner"] != local_owner:
            parser.error("The subscription owner must match this workspace's local worker")
        if not shutil.which(coding_profile["container_engine"]):
            parser.error("Install the configured Hermes container engine")
        registry["hermes-coding"] = {
            "type": "hermes_coding", "charge_cents": 10,
            "endpoint": f"http://127.0.0.1:{args.adapter_port}/hermes-coding",
            "key_env": "FLYWHEEL_SHIM_TOKEN",
        }
        registry["hermes-pr-review"] = dict(registry["hermes-coding"],type="http",
            endpoint=f"http://127.0.0.1:{args.adapter_port}/hermes-pr-review")
        shim_routes.extend(["hermes-coding","hermes-pr-review"])
    if args.with_browser:
        registry["browser"] = {
            "type": "http",
            "endpoint": f"http://127.0.0.1:{args.adapter_port}/browser",
            "charge_cents": 0,
            "key_env": "FLYWHEEL_SHIM_TOKEN",
        }
    users = [
        {"id": name, "role": role, "token": creds[name], "budget_cents": 5000}
        for name, role in [
            ("developer", "editor"),
            ("reviewer", "reviewer"),
            ("viewer", "viewer"),
            ("operator", "admin"),
        ]
    ]
    users[2]["read_owners"] = ["developer"]
    users[0]["worker_token"] = creds["runner"]
    identity=organization=None
    if deployment:
        from enterprise.bootstrap import configure, principals
        users=principals(deployment["users"],creds)
        if deployment.get("local_worker_owner"):
            owner=next((u for u in users if u["id"]==deployment["local_worker_owner"] and u["role"] in ("editor","admin")),None)
            if owner is None:
                parser.error("Choose a configured editor or admin for the private local worker")
            owner["worker_token"]=creds["runner"]
        private_json(keys,creds)
        from enterprise.bootstrap import validate_connections
        publisher_cfg=json.loads(args.github_publisher.read_text())
        reserved={publisher_cfg["webhook_secret_env"],"FLYWHEEL_SHIM_TOKEN"}
        if coding_profile.get("key_env"):
            if coding_profile["key_env"] in reserved:
                parser.error("Choose distinct model and publication credentials")
            reserved.add(coding_profile["key_env"])
        validate_connections(profiles,users,reserved)
        identity,organization=configure(STATE/"hub.sqlite",coding_profile,users,deployment,args.corporate.resolve().parent)
    private_json(STATE / "hub.json", {"users": users, "adapters": registry})
    private_json(STATE / "local-adapters.json", registry)
    def backend_port():
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            return sock.getsockname()[1]
    hub_backend, local_backend = backend_port(), backend_port()
    while local_backend == hub_backend:
        local_backend = backend_port()
    internal = f"http://127.0.0.1:{hub_backend}"
    hub = f"http://127.0.0.1:{args.hub_port}"
    local = f"http://127.0.0.1:{args.local_port}"
    common = dict(
        os.environ,
        FLYWHEEL_SHIM_TOKEN=os.environ.get("FLYWHEEL_SHIM_TOKEN", creds["shim"]),
    )
    if deployment:
        inherited=("PATH","HOME","USER","LOGNAME","TMPDIR","TEMP","TMP","SystemRoot","WINDIR","LANG","LC_ALL",
                   "XDG_RUNTIME_DIR","XDG_CONFIG_HOME","DOCKER_HOST","DOCKER_TLS_VERIFY","DOCKER_CERT_PATH",
                   "CONTAINER_HOST","SSL_CERT_FILE","SSL_CERT_DIR")
        common={name:os.environ[name] for name in inherited if name in os.environ}
        common["FLYWHEEL_SHIM_TOKEN"]=creds["shim"]
    from runner.console_service import CodingConsole
    coding = CodingConsole(STATE/"hub.sqlite", coding_profile, args.github_publisher)
    if coding.publisher:
        common.pop(coding.publisher.cfg["webhook_secret_env"], None)
    for profile in profiles.values():
        common.pop(profile["token_env"],None)
    procs = []
    servers = []
    stop = threading.Event()

    def start(command, **env):
        procs.append(subprocess.Popen(command, cwd=ROOT, env=dict(common, **env)))

    try:
        if args.with_browser:
            shim_routes.append("browser")
        if shim_routes:
            command = [sys.executable, str(ROOT / "examples/shim.py"), "--port", str(args.adapter_port)]
            for route in shim_routes:
                command.extend(["--enable", route])
            if args.hermes_coding:
                command.extend(["--coding-profile", str(args.hermes_coding.resolve()),
                                "--session-db", str(STATE/"hub.sqlite"), "--receipt-db", str(STATE/"hermes-coding.sqlite")])
                if personal:
                    command.extend(["--subscription-profile", *personal])
                if coding.publisher:
                    command.extend(["--publication-base", coding.publisher.cfg["base_branch"]])
            if args.hermes_model:
                command.extend(["--hermes-model", args.hermes_model])
            model_env = {}
            if deployment and coding_profile.get("key_env"):
                name=coding_profile["key_env"]
                if name in common or name in {p["token_env"] for p in profiles.values()} or name==coding.publisher.cfg["webhook_secret_env"]:
                    raise ValueError("Use a separate model credential")
                model_env[name]=os.environ[name]
            start(command,**model_env)
        start(
            [str(binary), "hub"],
            FLYWHEEL_CONFIG=str(STATE / "hub.json"),
            FLYWHEEL_DB=str(STATE / "hub.sqlite"),
            FLYWHEEL_BIND=f"127.0.0.1:{hub_backend}",
        )
        start(
            [str(binary), "local"],
            FLYWHEEL_BIND=f"127.0.0.1:{local_backend}",
            FLYWHEEL_CENTRAL_URL=internal,
            FLYWHEEL_LOCAL_ADAPTERS=str(STATE / "local-adapters.json"),
            **({"FLYWHEEL_WORKER_TOKEN":creds["runner"]} if not deployment or deployment.get("local_worker_owner") else {}),
        )
        for origin in [internal, f"http://127.0.0.1:{local_backend}"]:
            for _ in range(50):
                if any(proc.poll() is not None for proc in procs):
                    raise SystemExit(
                        "A service exited during startup. Check the log and port settings."
                    )
                try:
                    with urlopen(origin + "/mode", timeout=1) as response:
                        response.read()
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise SystemExit("Service readiness timed out.")
        intake = Intake(STATE/"hub.sqlite", {"users":users}, profiles, internal,
                       issue_repository=coding.publisher.cfg["repository"] if coding.publisher else None)
        for port,backend in [(args.hub_port,hub_backend),(args.local_port,local_backend)]:
            servers.append(gateway(port,backend,intake,coding,identity,organization))
        threading.Thread(target=intake.scheduler,args=(stop,),daemon=True).start()
        if deployment and deployment.get("auto_reviewer"):
            from enterprise.autopublish import run as publish_verified
            bot=next(u for u in users if u["id"]==deployment["auto_reviewer"])
            threading.Thread(target=publish_verified,args=(STATE/"hub.sqlite",internal,bot,coding.publisher,stop),daemon=True).start()
        if deployment:
            print("Corporate console ready behind the configured HTTPS identity proxy.",flush=True)
        else:
            print(
                "Local developer     " + local + "/#token=" + creds["developer"], flush=True
            )
            print(
                "Central developer   " + hub + "/#token=" + creds["developer"], flush=True
            )
            print("Central reviewer    " + hub + "/#token=" + creds["reviewer"], flush=True)
        print(
            "Ctrl+C stops both services. Run history persists in .flywheel/.",
            flush=True,
        )
        while all(p.poll() is None for p in procs):
            time.sleep(0.4)
        raise SystemExit("A service stopped. See its log above.")
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for server in servers:
            server.shutdown()
            server.server_close()
        for p in reversed(procs):
            if p.poll() is None:
                p.terminate()
        for p in procs:
            try:
                p.wait(timeout=3)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


if __name__ == "__main__":
    main()
