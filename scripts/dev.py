"""Start a persistent development workspace with separate UI and runtime processes. Python 3.12+, standard library."""

import sys

if sys.version_info < (3, 12):
    sys.exit(
        "Flywheel needs Python 3.12 or newer. This is Python %d.%d.%d at %s.\n"
        "Run the same command with a newer interpreter, for example: python3.13 %s\n"
        "On macOS, run: brew install python"
        % (sys.version_info[0], sys.version_info[1], sys.version_info[2], sys.executable, sys.argv[0])
    )

import argparse
import errno
import hashlib
from contextlib import contextmanager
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


@contextmanager
def copilot_cli(preferred):
    directory = ROOT / "desktop" / "copilot-cli"
    node = shutil.which("node")
    if not node:
        raise SystemExit("Install Node.js 22.12 or newer to use --copilot-cli")
    env = {k:v for k,v in os.environ.items() if k in ("PATH", "HOME", "USERPROFILE", "USER", "LOGNAME",
           "APPDATA", "LOCALAPPDATA", "SystemRoot", "TEMP", "TMP", "TMPDIR", "LANG", "COPILOT_HOME",
           "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
           "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE")}
    for attempt in range(2):
        with subprocess.Popen([node, str(directory / "connect.mjs"), preferred], cwd=directory,
                              env=env, stdout=subprocess.PIPE, text=True) as process:
            try:
                status = process.stdout.readline().strip()
                if status == "ready":
                    yield
                    return
                if status != "install-runtime":
                    raise SystemExit("Flywheel could not connect to Copilot CLI. See the connection message above.")
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
        if attempt:
            raise SystemExit("npm did not install the Copilot runtime for this platform. Check npm registry access and available disk space.")
        npm = shutil.which("npm")
        if not npm:
            raise SystemExit("Install npm to set up the Copilot CLI connection")
        print("Installing Flywheel's matching Copilot SDK and runtime…", file=sys.stderr, flush=True)
        subprocess.run([npm, "ci", "--include=optional", "--ignore-scripts", "--no-audit", "--no-fund"], cwd=directory, check=True)


def main():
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
    parser.add_argument("--trusted-host-fixtures", action="store_true",
                        help="Allow unisolated CLI or browser fixtures for trusted development inputs")
    parser.add_argument("--workflow-memory", action="store_true",
                        help="Start the workflow memory service using PostgreSQL and an embedding endpoint")
    parser.add_argument("--hermes-coding", type=Path, metavar="PROFILE",
                        help="Enable the sandboxed Hermes coding workflow for one pinned repository")
    parser.add_argument("--subscription", choices=["chatgpt", "copilot", "copilot-cli"],
                        help="Use the connected model on the owner's local coding worker")
    parser.add_argument("--copilot-cli", nargs="?", const="", metavar="MODEL",
                        help="Connect your GitHub Copilot CLI sign-in for local Hermes workflows")
    parser.add_argument("--github-publisher", type=Path, metavar="PROFILE",
                        help="Enable draft publication using a GitHub publisher profile")
    parser.add_argument("--bin", type=Path, help="Use an existing flywheel binary")
    parser.add_argument("--ca-bundle", default=os.environ.get("FLYWHEEL_CA_BUNDLE"), metavar="PATH",
                        help="PEM bundle to trust for the model bridge, GitHub and the image registry")
    parser.add_argument("--hub-port", type=int, default=7400)
    parser.add_argument("--local-port", type=int, default=7401)
    parser.add_argument("--adapter-port", type=int, default=7410)
    parser.add_argument("--intake-connections", type=Path,
                        help="Operator-owned JSON profiles for Jira, QMetry and GitHub")
    parser.add_argument("--corporate",type=Path,help="Corporate workspace, identity and organization profiles")
    args = parser.parse_args()
    if args.ca_bundle:
        bundle = Path(args.ca_bundle).expanduser()
        if not bundle.is_file():
            parser.error(f"{bundle} is not a file. Pass --ca-bundle with your organization's root certificate")
        for name in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE", "NODE_EXTRA_CA_CERTS"):
            os.environ[name] = str(bundle)
        print(f"trusting the certificates in {bundle}", flush=True)
    if args.copilot_cli is not None:
        model = args.copilot_cli
        saved_file = args.hermes_coding or STATE / "hermes-worker.json"
        if not model and saved_file.exists():
            try:
                saved = json.loads(saved_file.read_text(encoding="utf-8"))
                if saved.get("subscription", {}).get("provider") == "copilot-cli":
                    model = saved.get("model", "")
            except (AttributeError, ValueError):
                pass
        with copilot_cli(model):
            return launch(args, parser)
    return launch(args, parser)


def launch(args, parser):
    global STATE
    deployment=None
    if args.corporate:
        if not args.hermes_coding or not args.github_publisher:
            parser.error("--corporate requires the Hermes coding and publisher profiles")
        deployment=json.loads(args.corporate.read_text())
        STATE=(args.corporate.resolve().parent/deployment["state_dir"]).resolve()
        if STATE.is_relative_to(ROOT):
            parser.error("Choose a dedicated corporate state directory outside the code checkout")
    worker_file = STATE / "hermes-worker.json"
    coding_file = args.hermes_coding or (worker_file if not deployment and worker_file.is_file() else None)
    editable_worker = not (deployment or args.hermes_coding or args.subscription or args.github_publisher or args.trusted_host_fixtures)
    if (args.github_publisher or args.subscription) and not coding_file:
        parser.error("Save a Hermes worker in the local workspace or supply --hermes-coding PROFILE")
    coding_profile = personal = active_worker_settings = None
    worker_startup_error = ""
    runtimes = list(dict.fromkeys(args.runtime))
    overrides = json.loads(args.adapters.read_text()) if args.adapters else {}
    try:
        hermes_mode = resolve_hermes(runtimes, args.hermes_mode, args.hermes_model, overrides)
    except ValueError as error:
        parser.error(str(error))
    shim_routes = [r for r in runtimes if r in ("pi", "opencode")]
    if hermes_mode == "cli":
        shim_routes.append("hermes")
    if (shim_routes or args.with_browser) and not args.trusted_host_fixtures:
        parser.error("Host CLI and browser fixtures require --trusted-host-fixtures. Use the container runtime for untrusted inputs.")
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
    bundled = ROOT / "bin" / ("flywheel.exe" if os.name == "nt" else "flywheel")
    if args.bin:
        binary = args.bin.resolve()
    elif bundled.is_file():
        binary = bundled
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
    if not binary.is_file():
        raise SystemExit(f"Flywheel cannot find the engine at {binary}.")
    if not os.access(binary, os.X_OK):
        raise SystemExit(
            f"Flywheel cannot start {binary.name}: the file is not executable. "
            f"If macOS blocked the download, run: xattr -dr com.apple.quarantine . "
            f"and start again. See the macOS table in README.md."
        )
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
    if not all(key in creds for key in ("central-developer", "central-operator")):
        for key in ("central-developer", "central-operator"):
            creds.setdefault(key, secrets.token_urlsafe(32))
        private_json(keys, creds)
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
    if coding_file:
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
                parser.error("Start with --copilot-cli" if args.subscription=="copilot-cli" else
                             "Connect the selected plan with Flywheel: Connect a model subscription in VS Code")
        try:
            managed = not deployment and coding_file.resolve() == worker_file.resolve()
            saved = json.loads(coding_file.read_text(encoding="utf-8")) if managed else None
            coding_profile = load_profile(coding_file, personal)
            sub = coding_profile.get("subscription")
            if sub and sub["owner"] != local_owner:
                raise ValueError("The subscription owner must match this workspace's local worker")
            if not shutil.which(coding_profile["container_engine"]):
                raise ValueError("Install the configured Hermes container engine")
            if saved and saved.get("api_key") and coding_profile.get("key_env") and args.trusted_host_fixtures:
                raise ValueError("Start without trusted host fixtures to activate the saved model key")
            active_worker_settings = saved
        except (ValueError, OSError) as error:
            if not editable_worker:
                parser.error(str(error))
            if isinstance(error, OSError):
                worker_startup_error = "Check that the saved checkout folder still exists."
            elif isinstance(error, json.JSONDecodeError):
                worker_startup_error = "The saved profile could not be read. Enter and save the worker settings again."
            else:
                worker_startup_error = str(error)
            print("Saved Hermes worker setup needs attention. Open Configure worker in the local console.", file=sys.stderr)
            coding_profile = None
    if coding_profile:
        from runner.hermes_coding import REVIEW_SECONDS, adapter_timeout
        registry["hermes-coding"] = {
            "type": "hermes_coding", "charge_cents": 10,
            "endpoint": f"http://127.0.0.1:{args.adapter_port}/hermes-coding",
            "key_env": "FLYWHEEL_SHIM_TOKEN",
            "timeout_seconds": adapter_timeout(coding_profile),
        }
        # The review entry is an Http adapter: its wall follows review_seconds, not the coding budget.
        registry["hermes-pr-review"] = dict(registry["hermes-coding"])
        registry["hermes-pr-review"].update(type="http",
            timeout_seconds=coding_profile.get("review_seconds", REVIEW_SECONDS) + 20,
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
        reserved={"FLYWHEEL_SHIM_TOKEN"}
        if publisher_cfg.get("webhook_secret_env"):
            reserved.add(publisher_cfg["webhook_secret_env"])
        if coding_profile.get("key_env"):
            if coding_profile["key_env"] in reserved:
                parser.error("Choose distinct model and publication credentials")
            reserved.add(coding_profile["key_env"])
        validate_connections(profiles,users,reserved)
        identity,organization=configure(STATE/"hub.sqlite",coding_profile,users,deployment,args.corporate.resolve().parent)
    for user in users:
        if user["role"] in ("editor", "admin"):
            user["central_token"] = creds.setdefault("central-" + user["id"], secrets.token_urlsafe(32))
    private_json(keys, creds)
    catalog = {name: {"charge_cents": adapter.get("charge_cents", 0)}
               for name, adapter in registry.items()}
    private_json(STATE / "hub.json", {"users": users, "adapters": catalog})
    host_adapters = {name: adapter for name, adapter in registry.items() if adapter["type"] != "sandbox"}
    private_json(STATE / "local-adapters.json", host_adapters)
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
    common = {k: os.environ[k] for k in
              ("PATH", "SystemRoot", "WINDIR", "LANG", "TMPDIR", "TEMP", "TMP", "SSL_CERT_FILE", "SSL_CERT_DIR")
              if k in os.environ}
    control_env = {k: v for k, v in os.environ.items()
                   if k.startswith("FLYWHEEL_ORCHESTRATION_") or k == "FLYWHEEL_BUILD_PROFILE"}
    runtime_env = {key: os.environ[key] for adapter in host_adapters.values()
                   if (key := adapter.get("key_env")) and key in os.environ}
    runtime_env.setdefault("FLYWHEEL_SHIM_TOKEN", creds["shim"])
    from runner.console_service import CodingConsole
    workspace_id = hashlib.sha256(os.fsencode(STATE.resolve())).hexdigest()
    publisher_file = Path.home() / ".flywheel" / "publishers" / (workspace_id + ".json")
    coding = CodingConsole(STATE/"hub.sqlite", coding_profile, args.github_publisher,
                           publisher_file=publisher_file if editable_worker else None,
                           profile_file=worker_file if editable_worker else None,
                           active_settings=active_worker_settings,
                           model_key_available=bool(active_worker_settings and active_worker_settings.get("api_key")),
                           startup_error=worker_startup_error)
    procs = []
    servers = []
    stop = threading.Event()

    def wait_ready(origin):
        for _ in range(50):
            if any(proc.poll() is not None for proc in procs):
                raise SystemExit("A service exited during startup. Check the log and port settings.")
            try:
                with urlopen(origin + "/mode", timeout=1) as response:
                    response.read()
                return
            except OSError:
                time.sleep(0.1)
        raise SystemExit("Service readiness timed out.")

    def start(command, **env):
        try:
            procs.append(subprocess.Popen(command, cwd=ROOT, env={**common, **env}))
        except OSError as error:
            reason = error.strerror or str(error)
            if command[0] == str(binary):
                raise SystemExit(
                    f"Flywheel cannot run {binary.name}: {reason}. "
                    "The bundled engine may be built for another platform or blocked by the operating system; "
                    "use the archive for this machine (macos-arm64 for Apple silicon, macos-x64 for Intel Macs) "
                    "and see the macOS table in README.md."
                ) from None
            raise SystemExit(f"Flywheel cannot start {command[0]}: {reason}.") from None

    from memory import metrics
    metrics_db = metrics.workspace_journal(STATE/"hub.sqlite")
    hub_memory = {}
    memory_proc = None
    if args.workflow_memory:
        required = ("FLYWHEEL_MEMORY_DSN", "FLYWHEEL_MEMORY_WORKSPACE", "FLYWHEEL_EMBEDDINGS_URL",
                    "FLYWHEEL_EMBEDDINGS_MODEL", "FLYWHEEL_EMBEDDINGS_DIMENSIONS")
        missing = [key for key in required if not os.environ.get(key)]
        if missing:
            parser.error("Configure " + ", ".join(missing))
        import importlib.util
        if importlib.util.find_spec("psycopg") is None:
            parser.error("Install memory/requirements.txt for PostgreSQL support")
        memory_port = backend_port()
        while memory_port in (hub_backend, local_backend, args.hub_port, args.local_port, args.adapter_port):
            memory_port = backend_port()
        hub_memory = {"FLYWHEEL_MEMORY_TOKEN": secrets.token_urlsafe(32),
                      "FLYWHEEL_MEMORY_URL": f"http://127.0.0.1:{memory_port}"}
        memory_env = {k: os.environ[k] for k in (*required, "FLYWHEEL_EMBEDDINGS_KEY") if k in os.environ}
        memory_env.update({k:v for k,v in control_env.items() if k.startswith("FLYWHEEL_ORCHESTRATION_")})
        memory_env[metrics.ENV] = str(metrics_db)
        memory_env.update(common, FLYWHEEL_MEMORY_TOKEN=hub_memory["FLYWHEEL_MEMORY_TOKEN"])
        memory_command = [sys.executable, "-m", "memory.service", "--hub-db", str(STATE/"hub.sqlite"),
                          "--port", str(memory_port)]
    try:
        if args.workflow_memory:
            memory_proc = subprocess.Popen(memory_command, cwd=ROOT, env=memory_env)
            retry_at = time.monotonic() + 10
        if args.with_browser:
            shim_routes.append("browser")
        if shim_routes:
            command = [sys.executable, str(ROOT / "examples/shim.py"), "--port", str(args.adapter_port)]
            for route in shim_routes:
                command.extend(["--enable", route])
            if coding_profile:
                command.extend(["--coding-profile", str(coding_file.resolve()),
                                "--session-db", str(STATE/"hub.sqlite"), "--receipt-db", str(STATE/"hermes-coding.sqlite")])
                if personal:
                    command.extend(["--subscription-profile", *personal])
                if coding.publisher:
                    command.extend(["--publication-base", coding.publisher.cfg["base_branch"]])
            if args.hermes_model:
                command.extend(["--hermes-model", args.hermes_model])
            if deployment or coding_profile and not args.trusted_host_fixtures:
                names = ("HOME","USER","LOGNAME","XDG_RUNTIME_DIR","XDG_CONFIG_HOME","DOCKER_HOST",
                         "DOCKER_TLS_VERIFY","DOCKER_CERT_PATH","CONTAINER_HOST")
                fixture_env = {key:os.environ[key] for key in names if key in os.environ}
                if coding_profile.get("key_env"):
                    name = coding_profile["key_env"]
                    saved_key = active_worker_settings.get("api_key") if active_worker_settings else None
                    fixture_env[name] = saved_key or os.environ[name]
            else:
                fixture_env = {k:v for k,v in os.environ.items() if k not in control_env and not k.startswith(("FLYWHEEL_MEMORY_", "FLYWHEEL_EMBEDDINGS_", "FLYWHEEL_PUBLISH", "FLYWHEEL_PUBLICATION", "FLYWHEEL_IDENTITY", "FLYWHEEL_INTAKE_TOKENS", "FLYWHEEL_WORKER_GRANT"))}
            fixture_env.pop("FLYWHEEL_EXTENSION_GITHUB_TOKEN",None)
            fixture_env.pop(metrics.ENV,None)
            for profile in profiles.values():
                fixture_env.pop(profile["token_env"], None)
            if coding.publisher and "webhook_secret_env" in coding.publisher.cfg:
                fixture_env.pop(coding.publisher.cfg["webhook_secret_env"], None)
            fixture_env["FLYWHEEL_SHIM_TOKEN"] = runtime_env["FLYWHEEL_SHIM_TOKEN"]
            token_env = (coding_profile or {}).get("token_env")
            if token_env and token_env in os.environ:
                fixture_env[token_env] = os.environ[token_env]
            start(command, **fixture_env)
        start(
            [str(binary), "hub"],
            **control_env, **hub_memory,
            FLYWHEEL_CONFIG=str(STATE / "hub.json"),
            FLYWHEEL_DB=str(STATE / "hub.sqlite"),
            FLYWHEEL_BIND=f"127.0.0.1:{hub_backend}",
        )
        start(
            [str(binary), "local"],
            FLYWHEEL_BIND=f"127.0.0.1:{local_backend}",
            FLYWHEEL_CENTRAL_URL=internal,
        )
        wait_ready(internal)  # runtimes poll the hub; starting them first prints queue errors
        worker_tokens = [u[k] for u in users for k in ("worker_token", "central_token") if u.get(k)]
        for worker_token in worker_tokens:
            start([str(binary), "runtime"], **runtime_env,
                  FLYWHEEL_CENTRAL_URL=internal,
                  FLYWHEEL_WORKER_TOKEN=worker_token,
                  FLYWHEEL_LOCAL_ADAPTERS=str(STATE / "local-adapters.json"))
        for origin in [internal, f"http://127.0.0.1:{local_backend}"]:
            wait_ready(origin)
        intake = Intake(STATE/"hub.sqlite", {"users":users}, profiles, internal,
                       issue_repository=coding.publisher.cfg["repository"] if coding.publisher else None,
                       connection_file=None if deployment else STATE/"intake-credentials.json")
        for port,backend in [(args.hub_port,hub_backend),(args.local_port,local_backend)]:
            try:
                servers.append(gateway(port,backend,intake,coding,identity,organization,
                                       metrics_db=metrics_db,memory_service=hub_memory,
                                       local_worker_setup=editable_worker and port==args.local_port))
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
                raise SystemExit(
                    f"Port {port} is already in use, so the console cannot start. "
                    "Another Flywheel may still be running: stop it, or pick free ports "
                    "with --hub-port and --local-port."
                ) from None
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
            if memory_proc is not None and memory_proc.poll() is not None and time.monotonic() >= retry_at:
                print("Restarting workflow memory. Runs can continue during recovery.", file=sys.stderr)
                memory_proc = subprocess.Popen(memory_command, cwd=ROOT, env=memory_env)
                retry_at = time.monotonic() + 10
            time.sleep(0.4)
        raise SystemExit("A service stopped. See its log above.")
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        for server in servers:
            server.shutdown()
            server.server_close()
        if memory_proc is not None:
            procs.append(memory_proc)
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
