"""Start a persistent development workspace with separate UI and runtime processes. Python 3.9+, standard library."""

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
    parser.add_argument("--bin", type=Path, help="Use an existing flywheel binary")
    parser.add_argument("--hub-port", type=int, default=7400)
    parser.add_argument("--local-port", type=int, default=7401)
    parser.add_argument("--adapter-port", type=int, default=7410)
    parser.add_argument("--intake-connections", type=Path,
                        help="Operator-owned JSON profiles for Jira, QMetry and GitHub")
    args = parser.parse_args()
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
    STATE.mkdir(mode=0o700, exist_ok=True)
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
    for user in users:
        if user["role"] in ("editor", "admin"):
            user["central_token"] = creds["central-" + user["id"]]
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
    procs = []
    servers = []
    stop = threading.Event()

    def start(command, **env):
        procs.append(subprocess.Popen(command, cwd=ROOT, env={**common, **env}))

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
            if args.hermes_model:
                command.extend(["--hermes-model", args.hermes_model])
            fixture_env = {k:v for k,v in os.environ.items() if k not in control_env and not k.startswith(("FLYWHEEL_MEMORY_", "FLYWHEEL_EMBEDDINGS_", "FLYWHEEL_PUBLISH", "FLYWHEEL_PUBLICATION", "FLYWHEEL_IDENTITY", "FLYWHEEL_INTAKE_TOKENS", "FLYWHEEL_WORKER_GRANT"))}
            for profile in profiles.values():
                fixture_env.pop(profile["token_env"], None)
            fixture_env["FLYWHEEL_SHIM_TOKEN"] = runtime_env["FLYWHEEL_SHIM_TOKEN"]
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
        for credential in ("runner", "central-developer", "central-operator"):
            start([str(binary), "runtime"], **runtime_env,
                  FLYWHEEL_CENTRAL_URL=internal,
                  FLYWHEEL_WORKER_TOKEN=creds[credential],
                  FLYWHEEL_LOCAL_ADAPTERS=str(STATE / "local-adapters.json"))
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
        intake = Intake(STATE/"hub.sqlite", {"users":users}, profiles, internal)
        for port,backend in [(args.hub_port,hub_backend),(args.local_port,local_backend)]:
            servers.append(gateway(port,backend,intake))
        threading.Thread(target=intake.scheduler,args=(stop,),daemon=True).start()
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
