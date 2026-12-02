"""A separate GitHub App publisher. Socket requests cannot choose the destination or commit."""
import argparse
import json
import os
from pathlib import Path
import socketserver
import subprocess
import uuid

from worker import Hub, canonical
from delivery import Publisher
from github import GitHub


class PublisherHub(Hub):
    def call(self,path,body=None):
        return super().call(path.replace("/api/worker/", "/api/publisher/", 1),body)


class Service:
    def __init__(self,hub,cfg,provider):
        self.hub,self.cfg,self.provider=hub,cfg,provider

    def dispatch(self,op,action):
        if str(uuid.UUID(op))!=op:
            raise ValueError("Invalid operation")
        job=next(j for j in self.hub.jobs() if j["submit"]["identity"]["operation_id"]==op)
        state=job["state"]
        inputs=job["submit"]["inputs"]
        intent=state["intent"]
        if not intent or intent["repository"]!=self.cfg["repository"] or inputs["principal"]!=self.cfg["principal"]:
            raise ValueError("Authorized intent required")
        if action=="observe":
            fresh=self.provider.lookup_pr(intent["repository"],op,intent["base_ref"],intent["base_sha"],intent["head_ref"],intent["head_sha"])
            if (fresh and fresh.get("status")=="confirmed" and fresh.get("draft") is True
                and fresh.get("operation")==op and fresh.get("number")==state["receipts"]["draft_pr"]["draft_pr_number"]
                and all(fresh.get(k)==intent[k] for k in ("repository","base_ref","base_sha","head_ref","head_sha"))
                and self.provider.observe_branch(intent["repository"],intent["head_ref"])==intent["head_sha"]):
                return {"head_sha":intent["head_sha"]}
            return {"head_sha":self.provider.observe_branch(intent["repository"],intent["head_ref"]) or "unavailable",
                    "conflict":True}
        if action not in ("branch_push","draft_pr"):
            raise ValueError("Unknown action")
        if not state["proofs"] or state["head_sha"]!=intent["head_sha"]:
            raise ValueError("Current proof required")
        # The durable FW04 event is the source of the original sequence and identity.
        frame=next(e for e in self.hub.call("/api/worker/builds/"+op+"/journal") if e["kind"]=="publish_intent")
        db=Publisher(self.cfg["publisher_db"],self.provider,self.cfg["principal"],self.cfg["repository"],inputs["base_ref"])
        try:
            db.record(frame)
            if state["cancellation"]:
                db.cancel(frame)
            elif action=="branch_push" and self.cfg.get("object_store"):
                filename=Path(self.cfg["candidate_dir"])/(op+".pack")
                fd=os.open(filename,os.O_RDONLY|os.O_NOFOLLOW)
                with os.fdopen(fd,"rb") as f:
                    data=f.read(4194305)
                if len(data)>4194304:
                    raise ValueError("Candidate too large")
                git=["git","-C",self.cfg["object_store"]]
                subprocess.run(git+["index-pack","--strict","--stdin"],input=data,capture_output=True,check=True,timeout=30)
                parents=subprocess.check_output(git+["rev-list","--parents","-n","1",intent["head_sha"]],timeout=10).decode().split()
                if parents!=[intent["head_sha"],intent["base_sha"]]:
                    raise ValueError("Candidate parent mismatch")
            return db.step(frame,action,state["last_seq"]+1,observe_only=bool(state["cancellation"]))
        finally:
            db.db.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("profile",type=Path)
    cfg=json.loads(parser.parse_args().profile.read_text())
    hub=PublisherHub(os.environ["FLYWHEEL_CENTRAL_URL"],os.environ.get("FLYWHEEL_PUBLICATION_GRANT") or os.environ.get("FLYWHEEL_WORKER_TOKEN",""),
                     os.environ.get("FLYWHEEL_PUBLICATION_GRANT_FILE"))
    provider = GitHub.from_profile(cfg, os.environ.get("FLYWHEEL_PUBLISHER_TOKEN"),
                                   token_file=os.environ.get("FLYWHEEL_PUBLISHER_TOKEN_FILE"),
                                   object_store=cfg["object_store"])
    service=Service(hub,cfg,provider)
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            try:
                req=json.loads(self.rfile.readline(2048))
                reply=service.dispatch(req["operation"],req["action"])
                if req["action"]=="observe":
                    hub.update(req["operation"],"observed",head_sha=reply["head_sha"],matches=not reply.get("conflict",False))
                else:
                    job=next(j for j in hub.jobs() if j["submit"]["identity"]["operation_id"]==req["operation"])
                    prior=job["state"]["receipts"].get(req["action"])
                    if not prior or any(prior[k]!=reply[k] for k in ("status","operator_action","draft_pr_number")):
                        hub.update(req["operation"],"event",event=reply)
                reply={"recorded":True}
            except Exception:
                reply={"error":"Reconcile publication"}
            self.wfile.write(canonical(reply).encode()+b"\n")
    with socketserver.UnixStreamServer(cfg["publisher_socket"],Handler) as server:
        os.chmod(cfg["publisher_socket"],0o660)
        server.serve_forever()


if __name__=="__main__":
    main()
