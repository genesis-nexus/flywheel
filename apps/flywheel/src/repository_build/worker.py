"""Authorized repository-build worker. Run once per poll or use the foreground loop."""
from concurrent.futures import ThreadPoolExecutor
import argparse
import base64
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[4]
sys.path[:0]=[str(ROOT/"runtime/native-build"),str(ROOT/"runtime/build-validation"),str(ROOT/"crates/adapters/src/build_delivery")]
from isolation import canonical
from supervisor import Supervisor
from validator import Validator
_spec=importlib.util.spec_from_file_location("flywheel_file_lock",ROOT/"runner/file_lock.py")
file_lock=importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(file_lock)


class Hub:
    def __init__(self,url,token,grant_file=None):
        self.url,self.token,self.grant_file=url.rstrip("/"),token,grant_file

    def call(self,path,body=None):
        token=Path(self.grant_file).read_text().strip() if self.grant_file else self.token
        req=Request(self.url+path,None if body is None else canonical(body).encode(),
                    headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"})
        with urlopen(req,timeout=30) as r:
            return json.load(r)

    def jobs(self):
        return self.call("/api/worker/builds")

    def update(self,op,action,**fields):
        return self.call("/api/worker/builds/"+quote(op,safe=""),dict(action=action,**fields))


class PublisherClient:
    def __init__(self,path):
        self.path=path

    def __call__(self,op,kind):
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
            client.settimeout(90)
            client.connect(self.path)
            client.sendall(canonical(dict(operation=op,action=kind)).encode()+b"\n")
            with client.makefile("rb") as stream:
                reply=json.loads(stream.readline(65537))
        if "error" in reply:
            raise RuntimeError("Publisher requires reconciliation")
        return reply


class Worker:
    def __init__(self,config,hub,publish,supervisor=Supervisor):
        self.cfg,self.hub,self.publish,self.supervisor=config,hub,publish,supervisor

    def tick(self,job):
        submit,state,decision=job["submit"],job["state"],job["decision"]
        identity=submit["identity"]
        op=identity["operation_id"]
        directory=Path(self.cfg["private_dir"])
        directory.mkdir(mode=0o700,parents=True,exist_ok=True)
        with (directory/(op+".lock")).open("a") as lock:
            try:
                file_lock.lock(lock,blocking=False)
            except BlockingIOError:
                return
            # Another poller may have advanced the journal while this poll was in flight.
            current=next((j for j in self.hub.jobs() if j["submit"]["identity"]==identity),None)
            if not current:
                return
            self.advance(current,directory)

    def advance(self,job,directory):
        submit,state=job["submit"],job["state"]
        identity,inputs=submit["identity"],submit["inputs"]
        op=identity["operation_id"]
        seq=state["last_seq"]+1
        def event(kind,**fields):
            return dict(protocol="flywheel.build.v1",kind=kind,identity=identity,attempt=state["attempt"],seq=seq,**fields)
        def commit(frame):
            self.hub.update(op,"event",event=frame)
        if state["outcome"]=="verified_draft_pr":
            observed=self.publish(op,"observe")
            if observed.get("recorded"):
                return
            self.hub.update(op,"observed",head_sha=observed["head_sha"],matches=not observed.get("conflict",False))
            return
        if state["outcome"] in ("cancelled","no_change","failed"):
            self.hub.update(op,"observed",head_sha="")
            return
        if state["intent"]:
            receipts=state["receipts"]
            effect=next((k for k in ("branch_push","draft_pr") if receipts.get(k,{}).get("status")!="confirmed"),None)
            if effect is None:
                commit(event("outcome",status="verified_draft_pr",head_sha=state["head_sha"],reason="Draft and branch verified"))
                return
            if receipts.get(effect,{}).get("status") in ("unresolved","conflict") and state["outcome"]!="awaiting_reconciliation":
                commit(event("outcome",status="awaiting_reconciliation",head_sha=state["head_sha"],reason="Publisher observation pending"))
                return
            receipt=self.publish(op,effect)
            if receipt.get("recorded"):
                return
            old=receipts.get(effect)
            if old and all(old[k]==receipt[k] for k in ("status","operator_action","draft_pr_number")):
                if state["outcome"]!="awaiting_reconciliation":
                    commit(event("outcome",status="awaiting_reconciliation",head_sha=state["head_sha"],reason="Publisher observation pending"))
                return
            commit(receipt)
            return
        self.hub.update(op,"renew")
        backend=self.supervisor(self.cfg,dict(identity=identity,attempt=state["attempt"],reserved_cents=inputs["budget_cents"]))
        try:
            lookup=dict(protocol="flywheel.build.v1",kind="lookup",identity=identity,after_seq=0)
            journal=backend.exchange(lookup)
            if journal[0].get("code")=="unknown":
                backend.exchange(submit)
                journal=backend.exchange(lookup)
            if state["cancellation"] and not state["cancel_ack"]:
                ack=backend.exchange(dict(protocol="flywheel.build.v1",kind="cancel",identity=identity,reason=state["cancellation"]))[0]
                journal=backend.exchange(lookup)
                if ack["kind"]=="cancel_ack" and ack["seq"] < seq:
                    commit(event("cancel_ack",disposition=ack["disposition"]))
                    return
            for frame in journal[1:]:
                if frame["seq"]==seq:
                    commit(frame)
                    return
            phase=backend.row()["phase"]
            if phase=="queued":
                def execute():
                    child=self.supervisor(self.cfg,dict(identity=identity,attempt=state["attempt"],reserved_cents=inputs["budget_cents"]))
                    try:
                        try:
                            hints=self.hub.call("/api/worker/builds/"+op+"/memory")
                        except (OSError,ValueError):
                            hints=[]
                        child.work(hints)
                    finally:
                        child.db.close()
                with ThreadPoolExecutor(max_workers=1) as pool:
                    task=pool.submit(execute)
                    while not task.done():
                        live=next(j for j in self.hub.jobs() if j["submit"]["identity"]==identity)
                        if live["state"]["cancellation"]:
                            backend.exchange(dict(protocol="flywheel.build.v1",kind="cancel",identity=identity,reason=live["state"]["cancellation"]))
                        time.sleep(0.2)
                    task.result()
                return
            if phase in ("running","stopping"):
                backend.recover()
                return
            if phase not in ("candidate","handed_off"):
                return
            if state["cancellation"]:
                if state["cancel_ack"]=="reconcile_delivery":
                    # No intent crossed the hub's publication boundary.
                    commit(event("outcome",status="failed",head_sha=state["head_sha"],reason="Cancelled before publish intent"))
                return
            candidate=backend.candidate()
            proofs=Validator(self.cfg).validate(submit,candidate,state["head_sha"],state["attempt"],seq) if len(state["proofs"])<len(inputs["criteria"]) else []
            for proof in proofs:
                if proof["proof"]["verdict"]!="verified":
                    commit(event("outcome",status="failed",head_sha=state["head_sha"],reason=proof["proof"]["summary"]))
                    return
                if proof["proof"] not in state["proofs"].values():
                    proof["seq"]=seq
                    commit(proof)
                    return
            # Supply opaque objects for the separate trusted publisher only after validation.
            staging=Path(self.cfg["candidate_dir"])
            staging.mkdir(mode=0o750,parents=True,exist_ok=True)
            tmp=staging/(op+".tmp")
            with tmp.open("wb") as f:
                f.write(base64.b64decode(candidate["pack"],validate=True))
                f.flush()
                os.fsync(f.fileno())
            tmp.chmod(0o640)
            tmp.replace(staging/(op+".pack"))
            commit(event("publish_intent",destination=dict(repository=identity["repository"],base_ref=inputs["base_ref"],
                base_sha=inputs["base_sha"],head_ref="refs/heads/flywheel/"+op,expected_prior_sha=None,head_sha=candidate["head_sha"])))
        finally:
            backend.db.close()


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("profile",type=Path)
    parser.add_argument("--once",action="store_true")
    args=parser.parse_args()
    cfg=json.loads(args.profile.read_text())
    hub=Hub(os.environ["FLYWHEEL_CENTRAL_URL"],os.environ.get("FLYWHEEL_WORKER_TOKEN",""),os.environ.get("FLYWHEEL_WORKER_GRANT_FILE"))
    worker=Worker(cfg,hub,PublisherClient(cfg["publisher_socket"]))
    while True:
        for job in hub.jobs():
            try:
                worker.tick(job)
            except Exception as exc:
                if args.once:
                    raise
                print("Build requires retry or reconciliation:",type(exc).__name__,file=sys.stderr)
        if args.once:
            break
        time.sleep(2)


if __name__=="__main__":
    main()
