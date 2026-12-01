"""Exercise the intake gateway, real Rust hub/worker and a local build adapter."""
import base64
import concurrent.futures
import io
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import zipapp
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from smoke import api, port, wait
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from intake.gateway import gateway
from intake.providers import jira
from intake.service import Intake


class Build(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def do_POST(self):
        job=json.loads(self.rfile.read(int(self.headers["Content-Length"])))["job"]
        assert "SHOP-42" in job["brief"]
        self.server.started.set()
        assert self.server.release.wait(timeout=10)
        src=self.server.root/"checkout"
        src.mkdir(exist_ok=True)
        (src/"__main__.py").write_text("print('checkout accepted')\n")
        archive=self.server.root/"checkout.pyz"
        zipapp.create_archive(src,archive)
        assert subprocess.check_output([sys.executable,str(archive)]).strip()==b"checkout accepted"
        reply=json.dumps({"artifact":{"label":"Checkout build","body":"Objective and evidence. Built checkout.pyz and executed the packaged acceptance check. Output was checkout accepted.","repository":"test/checkout","url":None}}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(reply)


def main():
    binary=Path(sys.argv[1] if len(sys.argv)>1 else ROOT/"target/debug"/("flywheel.exe" if os.name=="nt" else "flywheel")).resolve()
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        adapter=ThreadingHTTPServer(("127.0.0.1",0),Build)
        adapter.started=threading.Event()
        adapter.release=threading.Event()
        adapter.root=root
        threading.Thread(target=adapter.serve_forever,daemon=True).start()
        users=[{"id":k,"role":role,"token":secrets.token_urlsafe(32),"budget_cents":100}
               for k,role in (("dev","editor"),("review","reviewer"),("other","viewer"))]
        dev,review,other=[u["token"] for u in users]
        users[0]["central_token"] = secrets.token_urlsafe(32)
        config={"users":users,"adapters":{"build":{"type":"http","endpoint":f"http://127.0.0.1:{adapter.server_port}/build","charge_cents":0},"demo":{"type":"demo"}}}
        cfg=root/"hub.json"
        cfg.write_text(json.dumps(config))
        registry=root/"registry.json"
        registry.write_text(json.dumps(config["adapters"]))
        backend=port()
        hub=f"http://127.0.0.1:{backend}"
        path=root/"hub.sqlite"
        env=dict(os.environ,FLYWHEEL_CONFIG=str(cfg),FLYWHEEL_DB=str(path),FLYWHEEL_BIND=f"127.0.0.1:{backend}")
        def boot():
            proc=subprocess.Popen([str(binary),"hub"],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
            wait(lambda:api(hub,"/api/state",dev))
            return proc
        proc=boot()
        runtime=subprocess.Popen([str(binary),"runtime"],env=dict(os.environ,FLYWHEEL_CENTRAL_URL=hub,
            FLYWHEEL_WORKER_TOKEN=users[0]["central_token"],FLYWHEEL_LOCAL_ADAPTERS=str(registry)))
        profile={"provider":"jira","site":"https://example.atlassian.net","email":"fixture@example.org","owners":["dev"],"audience":["dev","review"]}
        intake=Intake(path,config,{"Jira":profile},hub)
        server=gateway(0,backend,intake)
        base=f"http://127.0.0.1:{server.server_port}"
        def action(k,body=None):
            return api(base,"/api/intake/"+k,dev,body)
        def stop():
            proc.terminate()
            proc.wait(timeout=5)
        try:
            template=json.loads((ROOT/"templates/delivery.json").read_text())
            template["steps"][0]["adapter"]="build"
            template_id=api(hub,"/api/templates",dev,template)["id"]
            spec=dict(kind="jira",template=template_id,reviewer="review",target="central",repository="test/checkout",selector="project=SHOP",ready="Ready",connection="Jira",automatic=True)
            stage=["Draft"]
            def fixture(url,headers,params):
                assert url.endswith("/rest/api/3/search/jql") and headers["Authorization"].startswith("Basic ")
                return {"issues":[{"id":"42","key":"SHOP-42","fields":{"project":{"key":"SHOP"},"summary":"Build checkout","description":"Package and execute checkout","updated":stage[0],"status":{"name":stage[0]}}}],"isLast":True}
            def observe(profile,spec):
                return list(jira(profile,spec,"fixture-token",fixture))
            with patch("intake.service.collect",observe):
                source=action("create",spec)["id"]
                assert action("board")[0]["lane"]=="backlog"
                assert api(base,"/api/intake/board",review)==[]
                initial=action("state")["items"][0]
                action("hold",dict(source=source,id=initial["id"],revision=initial["revision"],reason="Waiting for design"))
                assert action("board")[0]["hold"]=="Waiting for design"
                stage[0]="Ready"
                action("pull",{"source":source})
                assert not action("state")["runs"] and action("board")[0]["lane"]=="blocked"
                current=action("state")["items"][0]
                action("release",dict(source=source,id=current["id"],revision=current["revision"]))
                action("pull",{"source":source})
                action("pull",{"source":source})
                assert len(action("state")["runs"])==1
            assert action("board")[0]["lane"]=="ready"
            stop()
            proc=boot()
            intake=Intake(path,config,{"Jira":profile},hub)
            with concurrent.futures.ThreadPoolExecutor(2) as pool:
                list(pool.map(lambda _:intake.dispatch(),range(2)))
            entry=action("state")["runs"][0]
            assert entry["run"],entry
            assert adapter.started.wait(timeout=5)
            running=action("board")[0]
            assert running["lane"]=="active" and running["cursor"]==0 and running["steps"]==3
            adapter.release.set()
            run=wait(lambda:(lambda r:r if r["status"]=="review" else None)(api(hub,"/api/runs/"+entry["run"],dev)))
            assert run["artifacts"] and (root/"checkout.pyz").exists()
            origin="/api/intake/origin/"+entry["id"]
            assert api(base,origin,dev)["snapshot"]["revision"]=="Ready"
            api(base,origin,other,status=403)
            api(base,origin,review,status=403)
            api(base,"/api/intake/state",review,status=403)
            assert api(base,"/api/intake/board",review)==[]
            assert api(base,"/api/state",review)["approvals"][0]["id"]==entry["run"]
            assert api(base,"/api/intake/board",other)==[]
            gate={"cursor":run["cursor"],"attempt":run["attempt"],"decision":"revise","note":"Check output again"}
            api(base,"/api/runs/"+entry["run"]+"/decision",review,gate)
            second=wait(lambda:(lambda b:b if b["attempt"]==2 and b["lane"]=="review" else None)(action("board")[0]))
            gate.update(cursor=second["cursor"],attempt=2,decision="approve")
            api(base,"/api/runs/"+entry["run"]+"/decision",review,gate)
            done=action("board")
            assert len(done)==1 and done[0]["lane"]=="done" and done[0]["cursor"]==done[0]["steps"]
            assert len(api(hub,"/api/state",dev)["runs"])==1
            upload=action("create",{**spec,"kind":"upload","connection":"","template":"delivery","family":"upload"})["id"]
            file={"source":upload,"name":"work.csv","bytes":base64.b64encode(b"ID,Title,Criteria\n42,Checkout,Verify totals\n").decode()}
            action("upload",file)
            item=next(i for i in action("state")["items"] if i["source"]==upload)
            assert item["state"]=="review"
            cmd=dict(source=upload,id=item["id"],brief="Verify totals after discount",revision=item["revision"])
            action("accept",cmd)
            action("upload",file)
            intake.dispatch()
            assert len(action("state")["runs"])==2
            print("PASS: Jira transition, real artifact build, restart, duplicate pulls, reviewer ACL and reviewed CSV reimport")
        finally:
            runtime.terminate()
            runtime.wait(timeout=5)
            stop()
            server.shutdown()
            adapter.shutdown()


if __name__=="__main__":
    main()
