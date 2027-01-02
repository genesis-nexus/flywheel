"""Measure real scoped source retrieval, windowed rollups and authenticated dashboard access."""
import json
import os
from pathlib import Path
import sqlite3
from contextlib import closing
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request,urlopen

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from benchmarks.repository_context.__main__ import create_repository
from benchmarks.repository_context.retrieval import build_index,retrieve
from benchmarks.repository_context.snapshot import Snapshot,Grant
from intake.gateway import gateway
from intake.service import Intake
from intake.store import db
from memory import metrics
from memory.dashboard import dashboard
from runner.hermes_observer import home_sizes
from runtime.repository_tools import RepositoryTools


class Metrics(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.hub=self.root/"hub.sqlite"
        self.journal=self.root/"context.sqlite"
        metrics.initialize(self.journal)
        env=patch.dict(os.environ,{metrics.ENV:str(self.journal)})
        env.start();self.addCleanup(env.stop)
        repo=self.root/"source";sha=create_repository(repo)["base_sha"]
        grant=Grant("alice","fixture/calendar",sha,("business_days.py",))
        self.snap=Snapshot(repo,grant,owner=grant.owner,repository=grant.repository,sha=sha)
        with db(self.hub) as c:c.executescript((ROOT/"db/schema.sql").read_text())
        self.people={k:dict(id=k,role="editor",token="test-"+k) for k in ("alice","reviewer","bob")}
        self.intake=Intake(self.hub,{"users":list(self.people.values())},{},"")

    def test_actual_queries_builds_reuse_fallback_and_budgets(self):
        index=self.root/"index.sqlite"
        packet=retrieve(self.snap,"D","weekday",index=self.root/"missing")
        self.assertEqual(packet["used"],"B")
        build_index(self.snap,index)
        build_index(self.snap,index)
        scored=retrieve(self.snap,"C","weekday",index=index,count_tokens=lambda s:len(s.split()),cap=120)
        tools=RepositoryTools(self.snap)
        tools.initial_map()
        tools.call("search",{"text":"secret-query-not-present"})
        with self.assertRaises((ValueError,PermissionError)):
            tools.call("read_lines",dict(path="private-file-name",start=1,end=5))
        data=metrics.report(self.journal,"alice",24)
        rows={(r["backend"],r["operation"]):r for r in data["operations"]}
        self.assertEqual(rows["text","lookup"]["requested"],"helix")
        self.assertEqual(rows["text","lookup"]["fallbacks"],1)
        self.assertEqual(rows["text","lookup"]["budget_bytes"],2000)
        self.assertEqual(rows["sqlite","lookup"]["model_tokens"],scored["budget_units"])
        self.assertEqual(rows["sqlite","lookup"]["budget_tokens"],120)
        self.assertEqual(rows["text","search"]["hits"],0)
        self.assertEqual(rows["text","read_lines"]["errors"],1)
        self.assertEqual(rows["sqlite","index_build"]["calls"],1)
        self.assertEqual(rows["sqlite","index_reuse"]["calls"],1)
        gauge=data["indexes"][0]
        self.assertGreater(gauge["nodes"],0)
        self.assertEqual(gauge["index_bytes"],index.stat().st_size)
        self.assertEqual(gauge["files"],1)
        self.assertEqual(metrics.report(self.journal,"bob",24)["operations"],[])
        self.assertNotIn("secret-query",self.journal.read_bytes().decode(errors="ignore"))

    def test_existing_sqlite_generation_and_unavailable_collector(self):
        dest=self.root/"existing.sqlite"
        with patch.dict(os.environ,{metrics.ENV:""}):build_index(self.snap,dest)
        retrieve(self.snap,"C","weekday",index=dest)
        report=metrics.report(self.journal,"alice",24)
        self.assertGreater(report["indexes"][0]["edges"],0)
        self.assertEqual(next(r for r in report["operations"] if r["operation"]=="index_open")["calls"],1)
        with patch.dict(os.environ,{metrics.ENV:str(self.root/"missing"/"journal")}):
            self.assertEqual(retrieve(self.snap,"C","weekday",index=dest)["used"],"C")
            self.assertEqual(metrics.report(metrics.configured(),"alice",24)["collector"],"unavailable")

    def test_corrupt_index_and_hermes_storage_measurements(self):
        broken=self.root/"bad.sqlite"
        broken.write_bytes(b"invalid database")
        with self.assertRaises(sqlite3.DatabaseError): retrieve(self.snap,"C","weekday",index=broken)
        row=metrics.report(self.journal,"alice",24)["operations"][0]
        self.assertEqual((row["operation"],row["errors"]),("index_open",1))
        (self.root/"state.db").write_bytes(b"1234567")
        (self.root/"memories").mkdir()
        (self.root/"memories"/"MEMORY.md").write_text("private")
        with patch.dict(os.environ,{"HERMES_HOME":str(self.root)}):
            self.assertEqual(home_sizes(),{"session_db_bytes":7,"memory_note_bytes":7})

    def test_concurrent_counters_and_expiry(self):
        def write(i):
            with metrics.retrieval("alice","text","search") as m:m["hits"]=1
        with ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(write,range(20)))
        r=metrics.report(self.journal,"alice",24)["operations"][0]
        self.assertEqual((r["calls"],r["hits"]),(20,20))
        with patch("memory.metrics.time.time",return_value=time.time()+31*86400):
            write(1)
            self.assertEqual(metrics.report(self.journal,"alice",720)["operations"][0]["calls"],1)
            with closing(sqlite3.connect(self.journal)) as c:self.assertEqual(c.execute("select count(*) from context_hour").fetchone()[0],1)

    def test_a_write_waits_for_the_lock_instead_of_being_dropped(self):
        # A second writer held the journal past the old quarter-second busy timeout, the write
        # raised, and the swallowed error dropped the whole increment: that is how twenty writes
        # through a four-thread pool came back as nineteen. The lock is held here for longer than
        # that window, so a short wait fails this test every time rather than by luck of scheduling.
        ready=threading.Event()
        def hold():
            holder=sqlite3.connect(self.journal,timeout=5)
            holder.execute("BEGIN IMMEDIATE")
            ready.set();time.sleep(0.6)
            holder.rollback();holder.close()
        t=threading.Thread(target=hold);t.start()
        ready.wait(5)
        with metrics.retrieval("alice","text","search") as m:m["hits"]=1
        t.join()
        r=metrics.report(self.journal,"alice",24)["operations"][0]
        self.assertEqual((r["calls"],r["hits"]),(1,1))

    def test_an_unopenable_collector_stays_quiet(self):
        # A missing collector path raises sqlite3.OperationalError, which is not an OSError, so
        # separating the two does not keep it quiet on its own. It is an ordinary state and must
        # not warn on every retrieval; only a contended journal does.
        with patch.dict(os.environ,{metrics.ENV:str(self.root/"missing"/"journal")}):
            with self.assertNoLogs(level="WARNING"):
                for _ in range(2):
                    with metrics.retrieval("alice","text","search") as m:m["hits"]=1

    def test_run_chart_counts_all_visible_runs_in_window(self):
        now = 2_000_000_123
        hour = now // 3600 * 3600
        day_start = hour - 23 * 3600
        with db(self.hub) as c:
            records = [("run-" + str(i), "alice", "alice", day_start, "review") for i in range(105)]
            records += [("shared", "bob", "alice", now, "completed"), ("private", "bob", "bob", now, "failed"),
                        ("earlier", "alice", "bob", day_start - 1, "failed"), ("future", "alice", "bob", now + 1, "queued")]
            for rid, owner, reviewer, created, status in records:
                c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)", (rid,owner,reviewer,"central",status,created,0,
                          json.dumps({"template_id":"hermes-coding"})))
        with patch("memory.metrics.time.time", return_value=now):
            for hours, interval, expected in [(24,3600,[(0,"review",105),(23,"completed",1)]),
                    (168,21600,[(23,"failed",1),(24,"review",105),(27,"completed",1)]),
                    (720,86400,[(28,"failed",1),(29,"completed",1),(29,"review",105)])]:
                result = dashboard(self.hub,self.journal,None,self.people["alice"],hours)
                self.assertEqual(result["run_interval"],interval)
                self.assertEqual([(r["bucket"],r["status"],r["runs"]) for r in result["run_activity"]],expected)
                self.assertEqual(len(result["runs"]),100)

    def test_gateway_scopes_runs_retrievals_and_agent_receipts(self):
        now=int(time.time())
        with db(self.hub) as c:
            for rid,owner,reviewer in (("shared","alice","reviewer"),("private","bob","bob")):
                c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
                          (rid,owner,reviewer,"central","completed",now,0,json.dumps({"template_id":"hermes-coding"})))
                for kind,payload in (("request",{"estimate":100}),("response",{"total":90}),("tool_start",{}),("tool_end",{}),("skill",{})):
                    c.execute("INSERT INTO hermes_activity VALUES(?,?,?,?,?,?,?)",
                              (rid,1,"worker","id",kind,now,json.dumps(payload)))
            c.execute("INSERT INTO hermes_activity VALUES(?,?,?,?,?,?,?)",("shared",1,"worker","new","request",now,"{}"))
        with metrics.retrieval("alice","text","search") as m:m["hits"]=1
        server=gateway(0,0,self.intake,metrics_db=self.journal)
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        def read(token,suffix=""):
            req=Request(f"http://127.0.0.1:{server.server_port}/api/metrics"+suffix,headers={"Authorization":"Bearer "+token})
            with urlopen(req) as response:return json.load(response)
        result=read("test-reviewer","?hours=24&owner=bob")
        self.assertEqual(result["operations"],[])
        self.assertEqual([r["id"] for r in result["runs"]],["shared"])
        self.assertEqual({k:result["agent"][k] for k in ("requests","reported","tokens","tools","skills")},
                         dict(requests=2,reported=1,tokens=90,tools=1,skills=1))
        self.assertEqual(result["lessons"]["status"],"disabled")
        self.assertEqual(read("test-alice")["operations"][0]["hits"],1)
        for token,query,status in (("invalid","",403),("test-alice","?hours=99",400)):
            with self.assertRaises(HTTPError) as bad:read(token,query)
            self.assertEqual(bad.exception.code,status)
        with db(self.hub) as c:c.execute("DELETE FROM hermes_activity WHERE kind='response'")
        self.assertIsNone(read("test-alice")["agent"]["tokens"])


if __name__=="__main__":
    unittest.main()
