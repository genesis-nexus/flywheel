"""Provider contracts, evidence extraction, baseline semantics and incomplete-page checks."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from intake.providers import collect, github, jira, projects, qmetry
from intake.files import extract
from intake.service import Intake
from intake.store import db


class Sources(unittest.TestCase):
    def test_jira_data_center_pages_and_pat(self):
        config = dict(site="https://corp.example/jira", deployment="data_center", projects=["PILOT"])
        spec = dict(selector="key = PILOT-1", ready="Ready", criteria_field="customfield_7")
        def fetch(url, headers, args):
            self.assertEqual(url, "https://corp.example/jira/rest/api/2/search")
            self.assertEqual(headers, {"Authorization":"Bearer fixture"})
            offset = args["startAt"]
            row = dict(id=str(offset), key=f"PILOT-{offset}", fields=dict(
                summary="Bug", description="Details", customfield_7="Criterion", updated="revision",
                status={"name":"Ready"}, project={"key":"PILOT" if offset == 1 else "OTHER"}))
            return dict(issues=[row], startAt=offset, total=2)
        rows = list(jira(config, spec, "fixture", fetch))
        self.assertEqual([row["link"] for row in rows], ["https://corp.example/jira/browse/PILOT-1"])
        self.assertIn("Criterion", rows[0]["body"])
        self.assertTrue(rows[0]["ready"])
        with self.assertRaises(ValueError):
            list(jira(config, spec, "fixture", lambda *args: dict(startAt=0, total=1, issues=[])))

    def test_repository_and_board_share_identity(self):
        issue={"node_id":"I_12","number":12,"title":"Checkout","body":"Check tax","state":"open",
               "labels":[{"name":"build"}],"html_url":"https://github.com/o/r/issues/12","updated_at":"v1"}
        def rest(url,headers):
            return [issue,dict(issue,pull_request={})] if "?" in url else {"id":33}
        s={"kind":"issues","selector":"o/r","ready":"build"}
        issues=list(github({},s,"fixture",rest))
        self.assertEqual(len(issues),1)
        def gql(url,headers,body):
            return {"data":{"node":{"url":"https://github.com/orgs/o/projects/7","items":{
                "pageInfo":{"hasNextPage":False},"nodes":[{"id":"card","isArchived":False,
                "fieldValueByName":{"name":"Ready"},"v0":{"title":"Sprint 2","startDate":"2026-11-30"},
                "content":{"__typename":"Issue","id":"I_12","title":"Checkout","body":"Check tax","url":issue["html_url"]}}]}}}}
        board=list(projects("P_1",{"ready":"Ready","project_fields":["Sprint"]}, {},gql))
        self.assertEqual(board[0]["key"],issues[0]["key"])
        self.assertTrue(board[0]["ready"])
        self.assertEqual(board[0]["evidence"]["fields"]["Sprint"]["title"],"Sprint 2")

    def test_typed_alerts(self):
        common={"state":"open","number":17,"html_url":"https://github.com/o/r","updated_at":"v2"}
        dep=dict(common,security_vulnerability={"package":{"name":"util","ecosystem":"pip"},
                 "severity":"high","first_patched_version":{"identifier":"1.3"},"vulnerable_version_range":"<1.3"},
                 dependency={"manifest_path":"requirements.txt"})
        scan=dict(common,rule={"id":"rule-1","description":"Check input"},tool={"name":"scanner"},
                  most_recent_instance={"ref":"refs/heads/main","location":{"path":"main.py"},"message":{"text":"Input check"}})
        def rest(url,headers):
            if "?" not in url:
                return {"id":99}
            return [dep] if "dependabot" in url else [scan]
        records=[next(github({}, {"kind":k,"ready":v,"selector":"o/r"},"fixture",rest))
                 for k,v in (("dependabot","high"),("scanning","refs/heads/main"))]
        self.assertNotEqual(records[0]["key"],records[1]["key"])
        self.assertTrue(all(r["valid"] and r["ready"] for r in records))

    def test_qmetry_execution_pagination(self):
        profile={"project":"SHOP","asset":"execution","method":"POST","path":"test-executions",
                 "rows":"results","id":"id","title":"summary","body":"failure","revision":"version",
                 "status":"status","page_size":1,"total_field":"total","evidence":{"cycle":"cycle"}}
        c={"site":"https://qmetry.example","collections":{"failures":profile}}
        def fetch(url,headers,params):
            self.assertEqual(headers["apiKey"],"fixture")
            i=params["startAt"]
            return {"total":2,"results":[dict(id=i,summary="Checkout",failure="Expected 3",version=2,status="FAIL",cycle="C1")]}
        rows=list(qmetry(c,{"selector":"failures","ready":"FAIL"},"fixture",fetch))
        self.assertEqual(len({r["key"] for r in rows}),2)
        self.assertEqual(rows[1]["evidence"]["cycle"],"C1")

    def test_office_pdf_image(self):
        import openpyxl
        from docx import Document
        import fitz
        from PIL import Image
        for ext in ("xlsx","docx","pdf","png"):
            b=io.BytesIO()
            if ext=="xlsx":
                w=openpyxl.Workbook()
                w.active.append(["ID","Title","Criteria"])
                w.active.append(["A","Checkout","Verify tax"])
                w.save(b)
            elif ext=="docx":
                d=Document()
                d.add_heading("Checkout")
                d.add_paragraph("Verify tax")
                d.save(b)
            elif ext=="pdf":
                with fitz.open() as d:
                    d.new_page().insert_text((40,40),"Verify tax")
                    b.write(d.tobytes())
            else:
                Image.new("RGB",(60,40),"white").save(b,format="PNG")
            h,rows=extract("requirements."+ext,b.getvalue(),{},"series")
            self.assertEqual(rows[0]["evidence"]["file_id"],h)
            if ext!="png":
                self.assertIn("Verify tax",rows[0]["body"])

    def test_board_retains_build_revisions_and_collapses_overlapping_sources(self):
        owner = {"id":"dev","role":"editor","central_token":"fixture","token":"unused"}
        cfg = {"users":[owner]}
        record = {"key":"github:I_12","title":"Checkout","body":"Verify tax",
                  "ready":True,"valid":True,"evidence":{},"revision":"1","link":"issue/12"}
        spec = dict(kind="issues", template="delivery", target="central", reviewer="dev",
                    repository="o/r", family="checkout", on_change=True, connection="gh",
                    selector="o/r", ready="Build")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"hub.db"
            with db(path) as c:
                c.executescript((ROOT/"db/schema.sql").read_text())
                c.execute("INSERT INTO templates VALUES('delivery',?)",
                          (json.dumps({"name":"Checkout delivery"}),))
            service = Intake(path,cfg,{"gh":{"provider":"github","owners":["dev"],"audience":["dev"]}},"unused")
            with patch("intake.service.collect",return_value=[record]):
                service.create("dev",spec,False)
                board_source = service.create("dev",dict(spec,kind="projects",selector="P_7"),False)["id"]
            self.assertEqual(len(service.board(owner)),1)
            row = service.state("dev")["items"][0]
            service.action("dev","accept",dict(id=row["id"],source=row["source"],revision=row["revision"],brief="Verify tax"))
            entry = service.state("dev")["runs"][0]
            with db(path) as c:
                snapshot={"brief":entry["brief"],"template_id":"delivery","cursor":0,"attempt":1,
                          "workflow":{"steps":[{"name":"Build"}]}}
                c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
                          ("run-7","dev","dev","central","failed",1,0,json.dumps(snapshot)))
            for status,label in [("failed","Build failed"),("budget_blocked","Budget limit"),("rejected","Rejected")]:
                with db(path) as c:
                    c.execute("UPDATE runs SET status=? WHERE id='run-7'",(status,))
                cards=service.board(owner)
                self.assertEqual([(c["lane"],c["label"]) for c in cards],[("blocked",label)])
            with patch("intake.service.collect",return_value=[dict(record,revision="2",body="Verify rounding")]):
                service.pull("dev",board_source)
            self.assertEqual({c["revision"] for c in service.board(owner)},{"1","2"})
            self.assertEqual([c["revision"] for c in service.board(owner) if c.get("run")],["1"])

    def test_partial_pull_preserves_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"db"
            with db(path) as c:
                c.executescript((ROOT/"db/schema.sql").read_text())
                c.execute("INSERT INTO templates VALUES('build','{}')")
            cfg={"users":[{"id":"a","role":"editor","central_token":"fixture","token":"unused"}]}
            profiles={"gh":{"provider":"github","owners":["a"],"audience":["a"]}}
            engine=Intake(path,cfg,profiles,"http://127.0.0.1")
            s=dict(kind="issues",target="central",template="build",reviewer="a",repository="o/r",
                   connection="gh",selector="o/r",automatic=True)
            r=dict(key="I",title="T",body="Text",ready=True,link="link",revision="1",evidence={},valid=True)
            with patch("intake.service.collect",return_value=[r]):
                src=engine.create("a",s,False)["id"]
            with patch("intake.service.collect",side_effect=ValueError("Incomplete page")):
                with self.assertRaises(ValueError):
                    engine.pull("a",src)
            state=engine.state("a")
            self.assertEqual(state["items"][0]["state"],"baseline")
            self.assertEqual(state["runs"],[])
            self.assertEqual(state["sources"][0]["failures"],1)


if __name__=="__main__":
    unittest.main()
