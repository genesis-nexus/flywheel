"""Real hub, reviewer decision, durable outbox and pgvector with replayed v1 evidence."""
import json
import os
from pathlib import Path
import secrets
import sys
import threading
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import build_pilot
from db import shared
from intake.store import db
from memory.service import listener
from memory.store import Memory
from smoke import api
from build_backend import FakeDocker

ROOT=build_pilot.ROOT
TRACE=json.loads((ROOT/"contracts/build-v1/examples/retry-exchange.json").read_text())


class BuildMemory(unittest.TestCase):
    def exercise(self):
        dsn=os.environ["FLYWHEEL_MEMORY_DSN"]
        broker=secrets.token_hex(32)
        service=SimpleNamespace()
        http=listener(0,service,broker)
        threading.Thread(target=http.serve_forever,daemon=True).start()
        self.addCleanup(http.server_close)
        self.addCleanup(http.shutdown)
        pilot=build_pilot.Pilot()
        self.addCleanup(pilot.doCleanups)
        with patch.dict(os.environ,FLYWHEEL_MEMORY_URL=f"http://127.0.0.1:{http.server_port}",FLYWHEEL_MEMORY_TOKEN=broker):
            pilot.setUp()
        pilot.cfg["budget_cents"]=12
        pilot.profile.write_text(json.dumps(pilot.cfg))
        path=pilot.profile.parent/"hub.sqlite"
        memory=Memory(path,dsn,"build-"+secrets.token_hex(8),SimpleNamespace(space="fixture",vector=lambda _: "[1,0,0]"))
        memory.migrate()
        service.build_recall,service.page,service.retire=memory.build_recall,memory.page,memory.retire
        workflow=json.loads((ROOT/"templates/repository-build.json").read_text())
        workflow["memory"]=True
        template=api(pilot.hub,"/api/templates",pilot.owner,workflow)["id"]
        twin=api(pilot.hub,"/api/templates",pilot.owner,workflow)["id"]
        def admit(n,tid=template):
            actor="owner-ada"
            page=list(build_pilot.jira_pages())[0]
            issue=page["issues"][0]
            issue.update(key=f"CAL-{n}",id=str(12000+n))
            def read(cfg,spec):
                return list(build_pilot.jira(cfg,spec,"fixture",lambda *args:page))
            with patch("intake.service.collect",read):
                issue["fields"]["status"]["name"]="In progress"
                src=pilot.intake.create(actor,dict(pilot.spec,template=tid),False)["id"]
                issue["fields"]["status"]["name"]="Ready"
                pilot.intake.pull(actor,src)
            item=next(i for i in pilot.intake.state(actor)["items"] if i["source"]==src and i["state"]=="review")
            pilot.intake.action(actor,"accept",dict(source=src,id=item["id"],brief=item["brief"],revision=item["revision"]))
            pilot.intake.dispatch()
            return next(j["submit"] for j in pilot.link.jobs() if j["submit"]["inputs"]["source_id"]=="jira/"+issue["key"] and j["state"]["last_seq"]==0)
        def prepare(sub,decision,note,changed=False):
            op=sub["identity"]["operation_id"]
            head="b"*40
            def decide(status):
                return api(pilot.urls[1],f"/api/builds/{op}/decision",pilot.reviewer,
                           dict(head_sha=head,decision=decision,note=note),status)
            seen=set()
            for event in TRACE:
                if "seq" not in event or event["seq"] in seen:
                    continue
                e=deepcopy(event)
                seen.add(e["seq"])
                e["identity"]=sub["identity"]
                if "proof" in e:
                    e["proof"].update(sub["inputs"]["criteria"][0],base_sha=sub["inputs"]["base_sha"],
                                      contract_digest=sub["inputs"]["contract_digest"])
                    if note=="failed validation":
                        e["proof"].update(verdict="failed",head_exit=1)
                if "destination" in e:
                    e["destination"].update(base_sha=sub["inputs"]["base_sha"],head_ref="refs/heads/flywheel/"+op)
                if e["kind"]=="usage":
                    e["total_cents"]=1
                pilot.link.update(op,"event",event=e)
                if note=="failed validation" and e["kind"]=="validation":
                    decide(404)
                    self.assertEqual(memory.deliver(),0)
                    return
                if e.get("status")=="awaiting_reconciliation":
                    decide(404)
                    self.assertEqual(memory.deliver(),0)
            pilot.link.update(op,"observed",head_sha=head,matches=True)
            decide(200)
            self.assertEqual(memory.deliver(),0)
            pilot.link.update(op,"observed",head_sha="c"*40 if changed else head,matches=not changed)

        prepare(admit(7),"approved","failed validation")
        prepare(admit(8),"rejected","discard rejection")
        self.assertEqual(memory.deliver(),0)
        prepare(admit(9),"approved","discard changed head",True)
        self.assertEqual(memory.deliver(),0)
        accepted=admit(10)
        note="Keep weekend exclusions in the regression fixture."
        prepare(accepted,"approved",note)
        with db(path) as c:
            staged=dict(c.execute("SELECT * FROM workflow_memory_outbox WHERE run_id=?",(accepted["identity"]["operation_id"],)).fetchone())
        self.assertEqual(memory.deliver(),1)
        # Simulate a committed vector write followed by loss of the outbox acknowledgment.
        with db(path) as c:
            c.execute("INSERT INTO workflow_memory_outbox VALUES ("+",".join("?" for _ in staged)+")",tuple(staged.values()))
        self.assertEqual(memory.deliver(),1)
        self.assertEqual(memory.deliver(),0)
        rows=api(pilot.urls[1],"/api/memory/"+template,pilot.owner)["items"]
        self.assertEqual([(r["text"],r["observations"]) for r in rows],[(note,1)])
        detail=memory.page("owner-ada",template,lesson=rows[0]["id"])["items"][0]
        self.assertEqual(detail["build"]["head_sha"],"b"*40)
        self.assertEqual(detail["build"]["reviewer"],"reviewer-lee")
        self.assertEqual(memory.page("member-bo",template)["items"],[])
        fresh=admit(11)["identity"]["operation_id"]
        route="/api/worker/builds/"+fresh+"/memory"
        self.assertEqual([h["text"] for h in pilot.link.call(route)],[note])
        self.assertEqual(memory.build_recall(fresh,"member-bo","central",1),[])
        self.assertEqual(memory.build_recall(fresh,"owner-ada","central",2),[])
        self.assertEqual(memory.build_recall(fresh,"owner-ada","local/owner-ada",1),[])
        other=admit(12,tid=twin)["identity"]["operation_id"]
        self.assertEqual(pilot.link.call("/api/worker/builds/"+other+"/memory"),[])
        api(pilot.hub,route,pilot.member,status=401)
        payloads=[]
        class Recorder(FakeDocker):
            def execute(self,name,config,payload):
                payloads.append(payload)
                return super().execute(name,config,payload)
        sandbox=Recorder()
        class Backend(build_pilot.Supervisor):
            def __init__(self,config,grant):
                super().__init__(config,grant,docker=sandbox)
        worker=build_pilot.Worker(pilot.cfg,pilot.link,None,Backend)
        def run_native(op):
            for _ in range(12):
                job=next(j for j in pilot.link.jobs() if j["submit"]["identity"]["operation_id"]==op)
                worker.tick(job)
                if api(pilot.hub,"/api/builds/"+op,pilot.owner)["lane"]=="Done":
                    return
            self.fail("Native worker failed to finish")
        run_native(fresh)
        self.assertEqual(payloads[-1]["memory"],[{"id":rows[0]["id"],"text":note}])
        api(pilot.hub,"/api/memory/"+template+"/"+str(rows[0]["id"])+"/retire",pilot.owner,{})
        last=admit(13)["identity"]["operation_id"]
        self.assertEqual(pilot.link.call("/api/worker/builds/"+last+"/memory"),[])
        http.shutdown()
        http.server_close()
        run_native(last)
        self.assertNotIn("memory",payloads[-1])


    def test_sqlite(self):
        self.exercise()

    def test_shared_postgres(self):
        space="build-memory-"+secrets.token_hex(12)
        with patch.dict(os.environ,FLYWHEEL_ORCHESTRATION_SPACE=space,
                        FLYWHEEL_ORCHESTRATION_DSN=os.environ["FLYWHEEL_MEMORY_DSN"],
                        FLYWHEEL_ORCHESTRATION_PYTHON=sys.executable):
            shared.initialize(None)
            try:
                self.exercise()
            finally:
                with shared.connection() as pg:
                    pg.execute(f"DELETE FROM {shared.TABLE} WHERE space=%s",(space,))


if __name__=="__main__":
    unittest.main()
