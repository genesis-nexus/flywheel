"""Loopback console gateway. Existing routes are served by their original Rust server."""
import http.client
import json
import re
import subprocess
from urllib.request import Request, urlopen
import threading
from .store import db
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from runtime.local_folders import browse_folders

ASSETS = Path(__file__).parent


def gateway(port, backend, intake, coding=None, identity=None, organization=None, *, local_worker_setup=False, metrics_db=None, memory_service=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self,status,data,mime):
            self.send_response(status)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(data)))
            self.send_header("Cache-Control","no-store")
            self.send_header("X-Content-Type-Options","nosniff")
            self.end_headers()
            self.wfile.write(data)

        def stream_worker_setup(self, path, body, user):
            from runner.console_service import CheckoutError
            started = False
            disconnected = False

            def emit(event):
                nonlocal started, disconnected
                if disconnected:
                    return
                try:
                    if not started:
                        self.send_response(200)
                        self.send_header("Content-Type", "application/x-ndjson")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.close_connection = True
                        started = True
                    self.wfile.write(json.dumps(event).encode() + b"\n")
                    self.wfile.flush()
                except OSError:
                    # Closing the dialog or connection must not interrupt an accepted save.
                    disconnected = True

            try:
                result = coding.profile_route("POST", path, body, user, local_worker_setup,
                                              report=lambda message: emit({"activity":message}))
            except Exception as error:
                if not started and not disconnected:
                    raise
                message = str(error) if isinstance(error, ValueError) else "Worker setup failed. Check the launcher and try again."
                emit({"error":message, "field":"checkout"} if isinstance(error, CheckoutError) else {"error":message})
            else:
                emit({"result":result})

        def handle_request(self):
            try:
                n = int(self.headers.get("Content-Length","0"))
                if n<0 or n>12*1024*1024 or self.headers.get("Transfer-Encoding"):
                    raise ValueError("Request exceeds the upload limit")
                body = self.rfile.read(n) if n else None
                path = urlsplit(self.path).path
                auth=self.headers.get("Authorization","")
                if identity and path.startswith("/api/"):
                    if path.startswith(("/api/worker/","/api/publisher/")):
                        raise PermissionError("Use the private worker interface")
                    auth=identity.internal_bearer(self.headers,self.command)
                if organization and path in ("/organization","/organization.js") and self.command=="GET":
                    name="console.html" if path=="/organization" else "console.js"
                    return self.send(200,(ASSETS.parent/"enterprise"/name).read_bytes(),
                                     "text/html; charset=utf-8" if name.endswith("html") else "text/javascript")
                if organization and path.startswith("/api/org/"):
                    user=intake.user(auth.removeprefix("Bearer "),read_board=True)
                    if self.command=="POST" and self.headers.get_content_type()!="application/json":
                        raise ValueError("Expected a JSON command")
                    result=organization.route(path,self.command,json.loads(body or b"{}"),user)
                    return self.send(200,json.dumps(result).encode(),"application/json")
                if self.command=="GET" and path in ("/intake-board.js","/intake-board.css"):
                    asset = "board.js" if path.endswith(".js") else "board.css"
                    return self.send(200,(ASSETS/asset).read_bytes(),"text/javascript" if asset.endswith(".js") else "text/css")
                if path in ("/intake","/intake.js","/intake-workspace.js") and self.command=="GET":
                    html = path=="/intake"
                    payload=(ASSETS/("index.html" if html else ("console.js" if path=="/intake.js" else "workspace.js"))).read_bytes()
                    if html and identity:
                        payload=payload.replace(b"</head>",b'<script src="/organization.js" defer></script></head>',1)
                    return self.send(200,payload,
                                     "text/html; charset=utf-8" if html else "text/javascript")
                if coding and path=="/webhooks/github" and self.command=="POST":
                    if not coding.publisher or not coding.secret:
                        return self.send(404,b"{}","application/json")
                    result=coding.publisher.webhook(self.headers,body or b"",coding.secret,intake.wake_issues)
                    return self.send(200,json.dumps(result).encode(),"application/json")
                if path=="/api/metrics":
                    if self.command!="GET":
                        raise ValueError("Read metrics with GET")
                    from memory.dashboard import dashboard
                    user = intake.user(auth.removeprefix("Bearer "),read_board=True)
                    hours = int(parse_qs(urlsplit(self.path).query).get("hours",["24"])[0])
                    journal = metrics_db or Path(intake.path).with_name("context-metrics.sqlite")
                    result = dashboard(intake.path,journal,memory_service,user,hours)
                    return self.send(200,json.dumps(result).encode(),"application/json")
                activity_match = re.fullmatch(r"/api/runs/([\w-]+)/activity",path)
                if activity_match or path in ("/api/extensions","/api/extensions/import","/api/extensions/select"):
                    from runner.activity import activity
                    from runner.extensions import catalog
                    user = intake.user(auth.removeprefix("Bearer "),read_board=True)
                    if activity_match and self.command=="GET":
                        result = activity(intake.path,activity_match[1],user)
                    elif activity_match:
                        raise ValueError("Read run activity with GET")
                    else:
                        if self.command=="POST" and self.headers.get_content_type()!="application/json":
                            raise ValueError("Expected a JSON command")
                        result = catalog(intake.path,self.command,path.removeprefix("/api/extensions").strip("/"),
                                         json.loads(body or b"{}"),user)
                    return self.send(200,json.dumps(result).encode(),"application/json")
                if path=="/api/local/folders":
                    if not local_worker_setup or identity:
                        raise PermissionError("Use the local workspace to browse folders")
                    user = intake.user(auth.removeprefix("Bearer "))
                    if user["id"]!="developer" and user["role"]!="admin":
                        raise PermissionError("Only the local workspace developer or operator can browse folders")
                    if self.command!="POST" or self.headers.get_content_type()!="application/json":
                        raise ValueError("Expected a folder picker request")
                    data = json.loads(body or b"{}")
                    if not isinstance(data,dict):
                        raise ValueError("Expected a folder picker request")
                    result = browse_folders(data.get("path"),ASSETS.parent)
                    return self.send(200,json.dumps(result).encode(),"application/json")
                if path.startswith("/api/browser-captures/") and self.command == "GET":
                    from runner.browser_captures import read
                    rid, key = path.removeprefix("/api/browser-captures/").split("/")
                    user = intake.user(auth.removeprefix("Bearer "), read_board=True)
                    capture = read(intake.path, rid, key, user)
                    return self.send(200,json.dumps(capture).encode(),"application/json")
                if coding and path.startswith("/api/coding/"):
                    user=intake.user(auth[7:] if auth.startswith("Bearer ") else "",read_board=True)
                    if self.command=="POST" and self.headers.get_content_type()!="application/json":
                        raise ValueError("Expected a JSON command")
                    from runner.sessions import Conflict
                    from runner.publisher import RemoteError
                    from runner.console_service import CheckoutError
                    try:
                        data = json.loads(body or b"{}")
                        if (self.command == "POST" and path in ("/api/coding/profile", "/api/coding/profile/check")
                                and self.headers.get("Accept") == "application/x-ndjson"):
                            return self.stream_worker_setup(path, data, user)
                        result=coding.route(self.command,path,data,user,local=local_worker_setup)
                    except PermissionError:
                        raise
                    except CheckoutError as ex:
                        return self.send(400,json.dumps({"error":str(ex),"field":"checkout"}).encode(),"application/json")
                    except (OSError,subprocess.SubprocessError):
                        if path.endswith("/publish"):
                            return self.send(502,b'{"error":"Publication could not be confirmed. Retry to reconcile the same draft PR."}',"application/json")
                        raise
                    except (Conflict,RemoteError) as ex:
                        return self.send(409 if isinstance(ex,Conflict) else 502,json.dumps({"error":str(ex)}).encode(),"application/json")
                    return self.send(200,json.dumps(result).encode(),"application/json")
                if path.startswith("/api/intake/"):
                    if path.startswith("/api/intake/origin/") and self.command == "GET":
                        receipt = path.rsplit("/",1)[1]
                        user = intake.user(auth[7:] if auth.startswith("Bearer ") else "",read_board=True)
                        with db(intake.path) as c:
                            row = c.execute("SELECT run,snapshot,actor,template,brief FROM intake_dispatch WHERE id=? AND owner=? AND run IS NOT NULL",(receipt,user["id"])).fetchone()
                        if not row:
                            raise PermissionError("Run unavailable")
                        # Delegate the evidence read to the same ACL as its run.
                        req = Request(intake.hub+"/api/runs/"+row["run"],headers={"Authorization":auth})
                        try:
                            with urlopen(req,timeout=10) as response:
                                response.read()
                        except OSError:
                            raise PermissionError("Run unavailable") from None
                        return self.send(200,json.dumps({**dict(row),"snapshot":json.loads(row["snapshot"])}).encode(),"application/json")
                    board_read = path=="/api/intake/board" and self.command=="GET"
                    user = intake.user(auth[7:] if auth.startswith("Bearer ") else "",read_board=board_read)
                    if board_read:
                        cards = intake.board(user)
                        req = Request(intake.hub+"/api/builds",headers={"Authorization":auth})
                        with urlopen(req,timeout=10) as reply:
                            builds = {b["operation_id"]:b for b in json.load(reply)}
                        for card in cards:
                            view = builds.pop(card.get("run"),None)
                            if view:
                                card.update(build=view,label=view["status"].replace("_"," "))
                        for op,view in builds.items():
                            if view["decision"]["reviewer"]==user["id"]:
                                cards.append(dict(id=op,kind="jira",reference=view["repository"],title="Review repository build",
                                                  lane="review",label="Draft awaits decision",build=view))
                        return self.send(200,json.dumps(cards).encode(),"application/json")
                    action = path.rsplit("/",1)[-1]
                    if action=="state" and self.command=="GET":
                        result = intake.state(user["id"])
                    elif self.command=="POST" and self.headers.get_content_type()=="application/json":
                        result = intake.action(user["id"],action,json.loads(body or b"{}"))
                    else:
                        raise ValueError("Invalid intake request")
                    return self.send(200,json.dumps(result).encode(),"application/json")
                upstream = http.client.HTTPConnection("127.0.0.1",backend,timeout=30)
                try:
                    forwarded={}
                    if self.headers.get("Content-Type"):
                        forwarded["Content-Type"]=self.headers["Content-Type"]
                    if auth and (not identity or path.startswith("/api/")):
                        forwarded["Authorization"]=auth
                    upstream.request(self.command,self.path,body=body,headers=forwarded)
                    response = upstream.getresponse()
                    payload = response.read()
                    mime = response.getheader("Content-Type","application/octet-stream")
                    if path=="/" and response.status==200:
                        payload=payload.replace(b"</head>",b'<meta name="flywheel-extensions" content="1"></head>',1)
                        if identity:
                            payload=payload.replace(b"<head>",b'<head><script src="/organization.js"></script>',1)
                            payload=payload.replace(b'<div class="session">',b'<div class="session"><a href="/organization">Organization</a>',1)
                        if coding:
                            payload = payload.replace(b"</head>",b'<meta name="flywheel-launcher" content="1"></head>',1)
                        payload = payload.replace(b"</body>", b'<script type="module" src="/intake-workspace.js"></script></body>',1)
                        payload = payload.replace(b'<div class="session">',b'<div class="session"><a href="/intake">Work intake</a>',1)
                    self.send(response.status,payload,mime)
                finally:
                    upstream.close()
            except Exception as e:
                self.send(403 if isinstance(e,PermissionError) else 400,
                          json.dumps({"error":intake.message(e)}).encode(),"application/json")

        do_GET = do_POST = handle_request

    server = ThreadingHTTPServer(("127.0.0.1",port),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server


def main():
    """Serve both consoles and run one intake scheduler against an existing hosted hub."""
    import argparse
    import os
    from contextlib import ExitStack
    from .service import Intake

    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--connections", type=Path, required=True)
    parser.add_argument("--hub-backend-port", type=int, default=7500)
    parser.add_argument("--local-backend-port", type=int, default=7501)
    parser.add_argument("--hub-port", type=int, default=7400)
    parser.add_argument("--local-port", type=int, default=7401)
    args = parser.parse_args()
    ports = [args.hub_backend_port, args.local_backend_port, args.hub_port, args.local_port]
    if len(set(ports)) != 4 or not all(1 <= port <= 65535 for port in ports):
        parser.error("Choose four distinct TCP ports between 1 and 65535")
    for key in ("FLYWHEEL_CONFIG", "FLYWHEEL_DB", "FLYWHEEL_IDENTITY_PROFILE", "FLYWHEEL_INTAKE_TOKENS"):
        if not os.environ.get(key):
            parser.error("Set " + key)
    intake = Intake(
        Path(os.environ["FLYWHEEL_DB"]), json.loads(Path(os.environ["FLYWHEEL_CONFIG"]).read_text()),
        json.loads(args.connections.read_text()), f"http://127.0.0.1:{args.hub_backend_port}",
    )
    from memory.metrics import workspace_journal
    journal = workspace_journal(intake.path)
    service = {k:os.environ[k] for k in ("FLYWHEEL_MEMORY_URL","FLYWHEEL_MEMORY_TOKEN") if os.getenv(k)}
    with ExitStack() as stack:
        for port, backend in [(args.hub_port, args.hub_backend_port), (args.local_port, args.local_backend_port)]:
            server = gateway(port, backend, intake, metrics_db=journal, memory_service=service if len(service)==2 else None)
            stack.callback(server.server_close)
            stack.callback(server.shutdown)
        try:
            intake.scheduler(threading.Event())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
