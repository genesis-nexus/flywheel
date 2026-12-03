"""Loopback console gateway. Existing routes are served by their original Rust server."""
import http.client
import json
import subprocess
from urllib.request import Request, urlopen
import threading
from .store import db
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ASSETS = Path(__file__).parent


def gateway(port, backend, intake, coding=None):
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

        def handle_request(self):
            try:
                n = int(self.headers.get("Content-Length","0"))
                if n<0 or n>12*1024*1024 or self.headers.get("Transfer-Encoding"):
                    raise ValueError("Request exceeds the upload limit")
                body = self.rfile.read(n) if n else None
                path = urlsplit(self.path).path
                if self.command=="GET" and path in ("/intake-board.js","/intake-board.css"):
                    asset = "board.js" if path.endswith(".js") else "board.css"
                    return self.send(200,(ASSETS/asset).read_bytes(),"text/javascript" if asset.endswith(".js") else "text/css")
                if path in ("/intake","/intake.js","/intake-workspace.js") and self.command=="GET":
                    html = path=="/intake"
                    return self.send(200,(ASSETS/("index.html" if html else ("console.js" if path=="/intake.js" else "workspace.js"))).read_bytes(),
                                     "text/html; charset=utf-8" if html else "text/javascript")
                if coding and path=="/webhooks/github" and self.command=="POST":
                    if not coding.publisher:
                        return self.send(404,b"{}","application/json")
                    result=coding.publisher.webhook(self.headers,body or b"",coding.secret,intake.wake_issues)
                    return self.send(200,json.dumps(result).encode(),"application/json")
                if coding and path.startswith("/api/coding/"):
                    auth=self.headers.get("Authorization","")
                    user=intake.user(auth[7:] if auth.startswith("Bearer ") else "",read_board=True)
                    if self.command=="POST" and self.headers.get_content_type()!="application/json":
                        raise ValueError("Expected a JSON command")
                    from runner.sessions import Conflict
                    from runner.publisher import RemoteError
                    try:
                        result=coding.route(self.command,path,json.loads(body or b"{}"),user)
                    except PermissionError:
                        raise
                    except (OSError,subprocess.SubprocessError):
                        if path.endswith("/publish"):
                            return self.send(502,b'{"error":"Publication could not be confirmed. Retry to reconcile the same draft PR."}',"application/json")
                        raise
                    except (Conflict,RemoteError) as ex:
                        return self.send(409 if isinstance(ex,Conflict) else 502,json.dumps({"error":str(ex)}).encode(),"application/json")
                    return self.send(200,json.dumps(result).encode(),"application/json")
                if path.startswith("/api/intake/"):
                    auth = self.headers.get("Authorization","")
                    if path.startswith("/api/intake/origin/") and self.command == "GET":
                        receipt = path.rsplit("/",1)[1]
                        with db(intake.path) as c:
                            row = c.execute("SELECT run,snapshot,actor,template,brief FROM intake_dispatch WHERE id=? AND run IS NOT NULL",(receipt,)).fetchone()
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
                        return self.send(200,json.dumps(intake.board(user)).encode(),"application/json")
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
                    forwarded = {k:v for k,v in self.headers.items() if k.lower() in ("authorization","content-type")}
                    upstream.request(self.command,self.path,body=body,headers=forwarded)
                    response = upstream.getresponse()
                    payload = response.read()
                    mime = response.getheader("Content-Type","application/octet-stream")
                    if path=="/" and response.status==200:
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
