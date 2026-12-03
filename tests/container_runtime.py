"""Run the deployment image against an authenticated hub and a fixture model on Linux."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer

from smoke import BIN, ROOT, Model, api, port, wait


def main():
    worker = secrets.token_urlsafe(32)
    human = secrets.token_urlsafe(32)
    stranger = secrets.token_urlsafe(32)
    provider = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    hub_port = port()
    hub = f"http://127.0.0.1:{hub_port}"
    try:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            registry = json.loads((ROOT / "runtime/adapters.json").read_text())
            registry["sandbox-model"].update(model="test-model", endpoint=f"http://127.0.0.1:{provider.server_port}/v1")
            adapter_file = root / "adapters.json"
            adapter_file.write_text(json.dumps(registry))
            adapter_file.chmod(0o644)
            config = root / "hub.json"
            config.write_text(json.dumps({
                "users": [
                    {"id": "owner", "role": "editor", "token": human, "worker_token": worker, "budget_cents": 1},
                    {"id": "other", "role": "admin", "token": stranger, "budget_cents": 1}
                ],
                "adapters": {"sandbox-model": {"charge_cents": 1}}
            }))
            server = subprocess.Popen([str(BIN), "hub"], env=dict(
                os.environ, FLYWHEEL_CONFIG=str(config), FLYWHEEL_DB=str(root / "hub.sqlite"),
                FLYWHEEL_BIND=f"127.0.0.1:{hub_port}"))
            try:
                wait(lambda: api(hub, "/api/state", human))
                workflow = json.loads((ROOT / "templates/delivery.json").read_text())
                workflow["budget_cents"] = 1
                workflow["steps"][0].update(adapter="sandbox-model", ceiling_cents=1)
                template = api(hub, "/api/templates", human, workflow)["id"]
                run = api(hub, "/api/runs", human, {
                    "template_id": template, "target": "local", "reviewer": "owner", "brief": "Verify container delivery"
                })
                worker_env = dict(os.environ, FLYWHEEL_WORKER_TOKEN=worker,
                                  FLYWHEEL_MODEL_KEY="fixture-secret", FLYWHEEL_RUN_ID=run["id"],
                                  FLYWHEEL_CENTRAL_URL=hub)
                subprocess.run([
                    "docker", "run", "--rm", "--init", "--network", "host", "--user", "65532:65532",
                    "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                    "--pids-limit", "64", "--memory", "512m", "--cpus", "1",
                    "--mount", f"type=bind,source={adapter_file},target=/opt/flywheel/adapters.json,readonly",
                    "-e", "FLYWHEEL_MODEL_KEY", "-e", "FLYWHEEL_WORKER_TOKEN",
                    "-e", "FLYWHEEL_RUN_ID", "-e", "FLYWHEEL_CENTRAL_URL",
                    "flywheel-runtime:check", "task"
                ], env=worker_env, check=True, timeout=90)
                current = api(hub, "/api/runs/" + run["id"], human)
                assert current["status"] == "review", current["events"][-1]["message"]
                assert current["spent_cents"] == 1
                assert "Test evidence for reviewer" in current["artifacts"][0]["artifact"]["body"]
                api(hub, "/api/runs/" + run["id"], stranger, status=404)
            finally:
                server.terminate()
                server.wait(timeout=10)
    finally:
        provider.shutdown()
        provider.server_close()
    print("PASS: non-root read-only OCI runtime, model completion, owner-scoped result")


if __name__ == "__main__":
    main()
