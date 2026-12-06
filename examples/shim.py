"""Operator-owned HTTP adapter examples. Only explicitly enabled routes run."""

import argparse
import hashlib
import hmac
import json
import os
import re
import tempfile
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def git_revision(checkout, ref):
    return subprocess.check_output(
        ["git", "--no-replace-objects", "-C", checkout, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
        text=True, timeout=10).strip()


def changed_files():
    checkout = os.environ["FLYWHEEL_BROWSER_CHECKOUT"]
    base = git_revision(checkout, os.environ["FLYWHEEL_BROWSER_BASE"])
    head = git_revision(checkout, os.environ.get("FLYWHEEL_BROWSER_REF", "HEAD"))
    # A rename out of a watched directory must include the old path.
    with tempfile.TemporaryFile() as listing:
        subprocess.run(["git", "--no-replace-objects", "-C", checkout, "diff", "--no-ext-diff", "--no-textconv",
                        "--no-renames", "--name-only", "-z", base, head, "--"],
                       stdout=listing, check=True, timeout=15)
        listing.seek(0)
        raw = listing.read(8193)
    paths = None
    if len(raw) <= 8192:
        try:
            names = raw.rstrip(b"\0").decode("utf-8").split("\0") if raw else []
            if len(names) <= 256 and all(p.isprintable() and len(p.encode()) <= 1024 for p in names):
                paths = names
        except UnicodeDecodeError:
            pass
    summary = "Incomplete path list. Run the browser check." if paths is None else f"{len(paths)} changed paths.\n" + "\n".join(paths)
    return {"label":"Git change receipt", "body":f"{base} → {head}\n{summary}", "url":None,
            "change_set":{"base":base, "head":head, "paths":paths}}


def browser_page(pinned=None):
    """Read the journey from the operator checkout at one immutable revision."""
    checkout = os.environ.get("FLYWHEEL_BROWSER_CHECKOUT")
    if pinned is not None and (not checkout or not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", pinned)):
        raise ValueError("A pinned browser check requires its original Git checkout")
    if checkout:
        git = ["git", "--no-replace-objects", "-C", checkout]
        revision = git_revision(checkout, pinned or os.environ.get("FLYWHEEL_BROWSER_REF", "HEAD"))
        html = subprocess.check_output([*git, "show", revision + ":examples/acceptance.html"], timeout=10)
    else:
        html = Path(__file__).with_name("acceptance.html").read_bytes()
        revision = "sha256:" + hashlib.sha256(html).hexdigest()
    return revision, html


def browser_artifact(job, database=None):
    from playwright.sync_api import sync_playwright

    changes = (job.get("previous") or {}).get("change_set")
    revision, html = browser_page(changes["head"] if changes else None)
    viewport = {"width": 960, "height": 640}
    url = "https://flywheel.invalid/acceptance"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ.get("FLYWHEEL_CHROMIUM"))
        page = browser.new_page(viewport=viewport, device_scale_factor=1, service_workers="block")
        page.route("**/*", lambda route: route.fulfill(body=html, content_type="text/html")
                   if route.request.url == url else route.abort())
        page.goto(url, timeout=10000)
        page.get_by_label("Release name").fill("Flywheel preview")
        page.get_by_role("button", name="Prepare release").click()
        result = page.get_by_role("status").inner_text()
        if result != "Flywheel preview is ready for review.":
            raise ValueError("The acceptance journey failed")
        title = page.title()
        png = page.screenshot(animations="disabled") if database else None
        browser.close()
    artifact = {
        "label": "Browser acceptance evidence",
        "tested_revision": revision,
        "body": f"Page title: {title}\nAction: submitted the release form.\nExpected result: Flywheel preview is ready for review.\nObserved result: {result}\nAttempt: {job['attempt']}",
        "url": None,
    }
    if database:
        from runner.browser_captures import save
        artifact["verification_id"] = save(database, job, {
            "revision": revision, "journey": "release-preparation/v1",
            "step": "submitted", "viewport": viewport,
        }, png)
    return artifact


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
            elif route == "git-changes":
                artifact = changed_files()
            elif route == "browser":
                artifact = browser_artifact(job, self.server.session_db)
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
    parser.add_argument("--port", type=int, default=7410)
    parser.add_argument(
        "--enable", choices=["browser", "git-changes", "hermes-coding", "hermes-pr-review", *CLI_COMMANDS], action="append", required=True
    )
    args = parser.parse_args()
    token = os.environ.get("FLYWHEEL_SHIM_TOKEN", "")
    if len(token) < 24:
        parser.error(
            "Set FLYWHEEL_SHIM_TOKEN to a random credential of 24 or more characters"
        )
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.session_db = args.session_db
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if set(args.enable) & {"hermes-coding","hermes-pr-review"}:
        if not args.coding_profile:
            parser.error("--enable hermes-coding requires --coding-profile")
        from runner.hermes_coding import CodingJobs, load_profile
        state = Path(__file__).resolve().parents[1] / ".flywheel"
        if not args.receipt_db:
            state.mkdir(mode=0o700, exist_ok=True)
        server.publication_base = args.publication_base
        server.coding_jobs = CodingJobs(args.receipt_db or state / "hermes-coding.sqlite")
        server.coding_profile = load_profile(args.coding_profile, args.subscription_profile)
    server.hermes_model = args.hermes_model
    server.token = token
    server.routes = set(args.enable)
    server.serve_forever()
