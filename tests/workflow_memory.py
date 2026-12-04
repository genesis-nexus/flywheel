"""Real hub, local UI relay and pgvector. The embedding endpoint is a deterministic fixture."""
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from smoke import ROOT, BIN, api, port, wait
sys.path.insert(0, str(ROOT))
from memory.embeddings import Embeddings
from memory.service import listener
from memory.store import Memory
from memory import metrics
from memory.dashboard import inventory


class Encoder(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.headers["Authorization"] == "Bearer fixture-key"
        assert payload["model"] == "fixture" and self.path == "/v1/embeddings"
        if self.server.offline:
            self.send_error(503)
            return
        # "chargeback" and "disputed payment" deliberately have no shared token.
        text = payload["input"].lower()
        if "chargeback" in text or "disputed payment" in text:
            vector = [1,0,0]
        elif "timeout" in text:
            vector = [0,1,0]
        else:
            vector = [0,0,1]
        raw = json.dumps({"data":[{"embedding":vector}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(raw)


def check_launcher(root, dsn, encoder):
    # Isolate the developer credentials and hub database from any existing workspace.
    state = root / "launcher"
    hport, lport = port(), port()
    origin = f"http://127.0.0.1:{lport}"
    command = [sys.executable, "-c",
               "from scripts import dev; import os; dev.STATE=dev.Path(os.environ['TEST_STATE']); dev.main()",
               "--bin",str(BIN),"--hub-port",str(hport),"--local-port",str(lport),"--workflow-memory"]
    env = dict(os.environ, TEST_STATE=str(state), FLYWHEEL_MEMORY_DSN=dsn,
               FLYWHEEL_MEMORY_WORKSPACE=secrets.token_hex(12), FLYWHEEL_EMBEDDINGS_URL=encoder.url,
               FLYWHEEL_EMBEDDINGS_MODEL=encoder.model, FLYWHEEL_EMBEDDINGS_DIMENSIONS="3",
               FLYWHEEL_EMBEDDINGS_KEY="fixture-key")
    proc = subprocess.Popen(command, cwd=ROOT, env=env, stdout=subprocess.DEVNULL)
    try:
        wait(lambda:(state/"dev-credentials.json").exists())
        token = json.loads((state/"dev-credentials.json").read_text())["developer"]
        wait(lambda:api(origin,"/api/state",token)["memory_available"])
        workflow = json.loads((ROOT/"templates/delivery.json").read_text())
        workflow["memory"] = True
        template = api(origin,"/api/templates",token,workflow)["id"]
        def run_and_review():
            run = api(origin,"/api/runs",token,dict(template_id=template,brief="Handle disputed payment",
                      reviewer="developer",target="local"))["id"]
            return wait(lambda:(lambda r: r if r["status"]=="review" else None)(api(origin,"/api/runs/"+run,token)))
        first = run_and_review()
        note = "Keep the processor transaction identifier."
        api(origin,"/api/runs/"+first["id"]+"/decision",token,dict(cursor=first["cursor"],
            attempt=first["attempt"],decision="approve",note=note))
        wait(lambda:api(origin,"/api/memory/"+template,token)["items"])
        second = run_and_review()
        assert note in second["artifacts"][0]["artifact"]["body"]
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
        proc.wait(timeout=12)


def main():
    dsn = os.environ["FLYWHEEL_MEMORY_DSN"]
    owner, other, worker, other_worker, broker = [secrets.token_urlsafe(32) for _ in range(5)]
    provider = ThreadingHTTPServer(("127.0.0.1", 0), Encoder)
    provider.offline = False
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    encoder = Embeddings(f"http://127.0.0.1:{provider.server_port}/v1/embeddings","fixture",3,"fixture-key")
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        journal = root/"context-metrics.sqlite"
        metrics.initialize(journal)
        os.environ[metrics.ENV] = str(journal)
        memory = Memory(root/"hub.sqlite", dsn, secrets.token_hex(8), encoder)
        memory.migrate()
        service = listener(0, memory, broker)
        threading.Thread(target=service.serve_forever, daemon=True).start()
        hport, lport = port(), port()
        hub, local = f"http://127.0.0.1:{hport}", f"http://127.0.0.1:{lport}"
        cfg = root/"hub.json"
        cfg.write_text(json.dumps({"adapters":{"demo":{"charge_cents":0}}, "users":[
            {"id":"a","role":"editor","token":owner,"central_token":worker,"budget_cents":1},
            {"id":"b","role":"admin","token":other,"central_token":other_worker,"budget_cents":1}]}))
        procs = []
        def start(mode, **env):
            p = subprocess.Popen([str(BIN),mode], env=dict(os.environ,**env))
            procs.append(p)
            return p
        def launch(template, user=owner, brief="disputed payment"):
            return api(local,"/api/runs",user,{"template_id":template,"target":"central",
                       "reviewer":"a" if user==owner else "b","brief":brief})["id"]
        def claim(run, credential=worker):
            result = api(hub,"/api/worker/claim",credential,{"run_id":run,"adapters":["demo"]})
            assert result is not None
            return result
        def complete(job, body="Objective and evidence. " * 6):
            api(hub,"/api/worker/"+job["run_id"]+"/finish",worker,{"lease_id":job["lease_id"],
                "result":{"Ok":{"cost_cents":0,"artifact":{"label":"test","body":body}}}})
        def decide(run, decision, note):
            state = api(hub,"/api/runs/"+run,owner)
            return api(local,"/api/runs/"+run+"/decision",owner,{"attempt":state["attempt"],
                "cursor":state["cursor"],"decision":decision,"note":note})
        try:
            url = f"http://127.0.0.1:{service.server_port}"
            start("hub",FLYWHEEL_CONFIG=str(cfg),FLYWHEEL_DB=str(root/"hub.sqlite"),
                  FLYWHEEL_BIND=f"127.0.0.1:{hport}",FLYWHEEL_MEMORY_URL=url,FLYWHEEL_MEMORY_TOKEN=broker)
            wait(lambda: api(hub,"/api/state",owner))
            start("local",FLYWHEEL_CENTRAL_URL=hub,FLYWHEEL_BIND=f"127.0.0.1:{lport}")
            wait(lambda: api(local,"/api/state",owner))
            workflow = json.loads((ROOT/"templates/delivery.json").read_text())
            workflow["memory"] = True
            template = api(hub,"/api/templates",owner,workflow)["id"]
            twin = api(hub,"/api/templates",owner,workflow)["id"]
            note = "Map chargeback reason codes."
            approved = launch(template)
            job = claim(approved)
            assert not job.get("memory")
            complete(job, "Insufficient")
            complete(claim(approved))
            decide(approved,"revise",note)
            assert memory.deliver() == 0
            complete(claim(approved))
            assert decide(approved,"approve","")["status"] == "completed"
            assert memory.deliver() == 2  # Reviewer correction and subsequently passed rubric.
            assert memory.deliver() == 0
            page = api(local,"/api/memory/"+template,owner)
            learned = next(i for i in page["items"] if i["text"]==note)
            assert learned["source_run"]==approved and learned["observations"]==1
            source = api(local,f"/api/memory/{template}?lesson={learned['id']}",owner)
            assert source["items"][0]["kind"]=="review_correction"
            assert api(hub,"/api/memory/"+template,other)["items"]==[]
            assert api(local,f"/api/memory/{template}?lesson={learned['id']}",other)["items"]==[]
            # Add enough newer lessons to evict the correction from the two-item startup context.
            for msg in ("Archive the audit reference", "Attach the invoice copy", "Record customer confirmation"):
                run = launch(template)
                complete(claim(run))
                decide(run,"approve",msg)
                assert memory.deliver()==1
            while memory.index_one():
                pass
            probe = launch(template)
            hits = claim(probe)
            assert note in [h["text"] for h in hits["memory"]]
            provider.offline = True
            assert note not in [h["text"] for h in memory.recall(probe,hits["lease_id"])]
            provider.offline = False
            complete(hits)
            decide(probe,"approve",note)
            assert memory.deliver()==1
            # Idempotent replay of the same provenance cannot strengthen the lesson again.
            with memory.pg() as db:
                row = dict(owner="a",workflow=template,step=0,note=note,run_id=probe,
                           attempt=1,gate=2,kind="approval_note",occurred=1)
                memory.observe(db,row)
            # A second agent in one template cannot receive the final agent's correction.
            two = dict(workflow,steps=[workflow["steps"][0], *workflow["steps"]])
            two_id = api(hub,"/api/templates",owner,two)["id"]
            run = launch(two_id)
            complete(claim(run))
            complete(claim(run))
            decide(run,"approve",note)
            assert memory.deliver()==1
            run = launch(two_id)
            first = claim(run)
            assert not first.get("memory")
            complete(first)
            last = claim(run)
            assert last["memory"][0]["text"]==note
            complete(last)
            decide(run,"reject","Stop this run.")
            assert memory.deliver()==0
            fixture_run = launch(template)
            task = start("task",FLYWHEEL_CENTRAL_URL=hub,FLYWHEEL_WORKER_TOKEN=worker,FLYWHEEL_RUN_ID=fixture_run)
            assert task.wait(timeout=10)==0
            evidence = api(local,"/api/runs/"+fixture_run,owner)["artifacts"][0]["artifact"]["body"]
            assert note in evidence
            events = api(local,"/api/runs/"+fixture_run,owner)["events"]
            assert any(e["actor"]=="memory" and f"#{learned['id']}" in e["message"] for e in events)
            follow = launch(template)
            recalled = claim(follow)
            assert any(h["text"]==note and h["observations"]==2 for h in recalled["memory"])
            separate = Memory(root/"hub.sqlite",dsn,"separate-"+memory.workspace,encoder)
            assert separate.recall(follow,recalled["lease_id"])==[]
            assert len(recalled["memory"])<=5 and sum(len(h["text"].encode()) for h in recalled["memory"])<=2400
            assert memory.recall(follow,"invalid")==[]
            assert not claim(launch(twin)).get("memory")
            assert not claim(launch(template,other),other_worker).get("memory")
            assert not claim(launch("delivery")).get("memory")
            provider.offline = True
            assert any(h["id"]==learned["id"] for h in memory.recall(follow,recalled["lease_id"]))
            api(hub,f"/api/memory/{template}/{learned['id']}/retire",other,{})
            assert any(h["id"]==learned["id"] for h in memory.recall(follow,recalled["lease_id"]))
            api(local,f"/api/memory/{template}/{learned['id']}/retire",owner,{})
            assert all(h["id"]!=learned["id"] for h in memory.recall(follow,recalled["lease_id"]))
            account = inventory({"FLYWHEEL_MEMORY_URL":url,"FLYWHEEL_MEMORY_TOKEN":broker},"a")
            assert account["status"]=="available" and account["retired"]>=1 and account["note_bytes"]>0
            measured=metrics.report(journal,"a",24)["operations"]
            recall=next(row for row in measured if row["operation"]=="lesson_recall")
            assert recall["hits"]>0 and recall["embedding_errors"]>0 and recall["context_bytes"]>0
            api(url,"/recall",worker,{"run":follow,"lease":recalled["lease_id"]},401)
            service.shutdown()
            service.server_close()
            outage = launch(template)
            unavailable = claim(outage)
            assert not unavailable.get("memory")
            complete(unavailable)
            decide(outage,"approve","Keep the offline recovery reference.")
            assert memory.deliver()==1
            provider.offline = False
            check_launcher(root,dsn,encoder)
            print("PASS: approved learning, provenance, scoped hybrid recall, replay, retirement and degraded recall")
        finally:
            for proc in procs:
                proc.terminate()
            for proc in procs:
                proc.wait(timeout=10)
            for server in (service,provider):
                server.shutdown()
                server.server_close()


if __name__=="__main__":
    main()
