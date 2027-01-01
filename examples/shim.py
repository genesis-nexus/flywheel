"""Operator-owned HTTP adapter examples. Only explicitly enabled routes run."""

import argparse
import hmac
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def browser_artifact(job):
    from playwright.sync_api import sync_playwright

    fixture = Path(__file__).with_name("acceptance.html")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=os.environ.get("FLYWHEEL_CHROMIUM")
        )
        page = browser.new_page()
        page.goto(fixture.as_uri(), timeout=10000)
        page.get_by_label("Release name").fill("Flywheel preview")
        page.get_by_role("button", name="Prepare release").click()
        result = page.get_by_role("status").inner_text()
        if result != "Flywheel preview is ready for review.":
            raise ValueError("The acceptance journey failed")
        title = page.title()
        browser.close()
    return {
        "label": "Browser acceptance evidence",
        "body": f"Page title: {title}\nAction: submitted the release form.\nExpected result: Flywheel preview is ready for review.\nObserved result: {result}\nAttempt: {job['attempt']}",
        "url": None,
    }


CLI_COMMANDS = {
    "hermes": ["hermes", "chat", "--quiet", "--query-file", "-"],
    "pi": ["pi", "--print", "--no-tools", "--no-session"],
    "opencode": ["opencode", "run", "--agent", "plan"],
}


def cli_artifact(runtime, job, hermes_model=None):
    prompt = json.dumps(
        {k: job[k] for k in ["instruction", "brief", "feedback", "previous", "workflow_memory"] if k in job},
        ensure_ascii=False,
    )
    command = CLI_COMMANDS[runtime]
    if runtime == "hermes" and hermes_model:
        command = [*command, "--model", hermes_model]
    result = subprocess.run(
        command,
        input=prompt,
        text=True,
        capture_output=True,
        timeout=60,
        check=True,
    )
    return {"label": {"hermes": "Hermes review brief", "pi": "Pi review brief", "opencode": "OpenCode review brief"}[runtime], "body": result.stdout.strip(), "url": None}


class Handler(BaseHTTPRequestHandler):
    def reply(self, code, value):
        body = json.dumps(value).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not hmac.compare_digest(
            self.headers.get("Authorization", ""), "Bearer " + self.server.token
        ):
            return self.reply(401, {"error": "Unauthorized"})
        route = self.path.strip("/")
        if route not in self.server.routes:
            return self.reply(404, {"error": "Adapter unavailable"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 160000:
                return self.reply(400, {"error": "Invalid body size"})
            request = json.loads(self.rfile.read(length))
            if request["protocol"] != "flywheel.agent.v1":
                return self.reply(400, {"error": "Unsupported protocol"})
            job = request["job"]
            if route in ("hermes-coding","hermes-pr-review"):
                from runner.hermes_coding import CodingError, coding_artifact
                try:
                    def work():
                        from runner.subscriptions import authorize
                        try:
                            authorize(self.server.session_db, self.server.coding_profile, job, route)
                        except ValueError as exc:
                            raise CodingError(str(exc)) from exc
                        if self.server.session_db:
                            from enterprise.policy import authorize_worker
                            authorize_worker(self.server.session_db,job["run_id"],self.server.coding_profile)
                        from runner.activity import execution_context
                        with execution_context(self.server.session_db,job,self.server.coding_profile) as profile:
                            if route=="hermes-pr-review":
                                from runner.pr_review import review_job
                                return review_job(self.server.session_db,profile,job)
                            from runner.sessions import WorkerSession
                            session = None
                            if self.server.session_db:
                                session = WorkerSession.for_job(self.server.session_db,job,self.server.publication_base,
                                                                profile["repository"])
                            return coding_artifact(profile,job,session)
                    artifact = self.server.coding_jobs.execute(
                        self.headers.get("Idempotency-Key"), job,
                        work,
                    )
                except CodingError as error:
                    return self.reply(422, {"error": str(error)})
            elif route == "evolve":
                from runner.hermes_coding import CodingError
                try:
                    artifact = self.server.evolve_jobs.execute(
                        self.headers.get("Idempotency-Key"), job, lambda: self.server.evolution.artifact(job))
                except CodingError as error:
                    return self.reply(422, {"error": str(error)})
            elif route == "browser":
                artifact = browser_artifact(job)
            else:
                artifact = cli_artifact(route, job, self.server.hermes_model)
            return self.reply(200, {"artifact": artifact})
        except Exception as exc:
            print(f"Adapter failure: {type(exc).__name__}", flush=True)
            return self.reply(502, {"error": "Adapter failed"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hermes-model", help="Model override for the Hermes CLI route")
    parser.add_argument("--publication-base", help="Configured GitHub App target branch")
    parser.add_argument("--receipt-db",type=Path,help="Private worker receipt database")
    parser.add_argument("--session-db", type=Path, help="Launcher hub database for live controls")
    parser.add_argument("--subscription-profile", nargs=3, metavar=("PROVIDER","OWNER","MODEL"),
                        help="Personal model selection pinned by the local launcher")
    parser.add_argument("--coding-profile", type=Path, help="Operator-owned Hermes coding configuration")
    parser.add_argument("--evolve-step", type=Path, help="Trusted, fixed evolution step JSON")
    parser.add_argument("--evolve-repo", type=Path, default=Path.cwd())
    parser.add_argument("--evolve-revision", default="HEAD")
    parser.add_argument("--evolve-image", help="Pinned, locally available evaluation image")
    parser.add_argument("--evolve-profile", type=Path, help="Enable metered evolution calls using this worker")
    parser.add_argument("--port", type=int, default=7410)
    parser.add_argument(
        "--enable", choices=["browser", "evolve", "hermes-coding", "hermes-pr-review", *CLI_COMMANDS], action="append", required=True
    )
    args = parser.parse_args()
    token = os.environ.get("FLYWHEEL_SHIM_TOKEN", "")
    if len(token) < 24:
        parser.error(
            "Set FLYWHEEL_SHIM_TOKEN to a random credential of 24 or more characters"
        )
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    if set(args.enable) & {"hermes-coding","hermes-pr-review"}:
        if not args.coding_profile:
            parser.error("--enable hermes-coding requires --coding-profile")
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        from runner.hermes_coding import CodingJobs, adapter_timeout, load_profile
        state = Path(__file__).resolve().parents[1] / ".flywheel"
        if not args.receipt_db:
            state.mkdir(mode=0o700, exist_ok=True)
        server.publication_base = args.publication_base
        server.session_db = args.session_db
        server.coding_profile = load_profile(args.coding_profile, args.subscription_profile)
        server.coding_jobs = CodingJobs(args.receipt_db or state / "hermes-coding.sqlite",
                                        unresolved_after=adapter_timeout(server.coding_profile))
    if "evolve" in args.enable:
        if not args.evolve_step:
            parser.error("--enable evolve requires --evolve-step")
        root = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(root))
        from evolve.adapter import Binding, REQUEST_SECONDS
        from runner.hermes_coding import CodingJobs
        state = root / ".flywheel"
        state.mkdir(mode=0o700, exist_ok=True)
        try:
            server.evolution = Binding(args.evolve_step, args.evolve_repo, args.evolve_revision,
                                       args.evolve_image, args.evolve_profile, state, args.session_db)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        server.evolve_jobs = CodingJobs(args.receipt_db or state / "evolve-receipts.sqlite",
                                        unresolved_after=REQUEST_SECONDS)
    server.hermes_model = args.hermes_model
    server.token = token
    server.routes = set(args.enable)
    server.serve_forever()
