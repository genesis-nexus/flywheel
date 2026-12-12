"""Exercise imports, run pinning, HTTP permissions and the live worker receipt pipe."""
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from intake.gateway import gateway
from intake.service import Intake
from intake.store import db
from runner.activity import activity, execution_context, mounts, telemetry_stream
from runner.extensions import catalog, package
from runner.subscriptions import hermes_command


class GitObjects:
    def __init__(self):
        self.revision = "a"*40
        self.nodes = []
        self.blobs = {}
        self.headers = []
        for path,data in {"SKILL.md":"---\nname: review\n---\nReview this file.", "plugin.yaml":"name: review\n",
                          "__init__.py":"def register(ctx): pass","server.py":"print('fixture')",
                          "helpers/check":"#!/bin/sh\nexit 0"}.items():
            raw = data.encode()
            oid = hashlib.sha1(b"blob "+str(len(raw)).encode()+b"\0"+raw).hexdigest()
            self.blobs[oid] = base64.b64encode(raw).decode()
            self.nodes.append(dict(path=path,type="blob",sha=oid,size=len(raw),
                                   mode="100755" if path=="helpers/check" else "100644"))

    def get(self,url,headers):
        self.headers.append(headers.copy())
        prefix = "https://api.github.com/repos/acme/review/"
        assert url.startswith(prefix)
        route = url[len(prefix):]
        if route in ("commits/HEAD","commits/feature%2Fskills"): return {"sha":self.revision,"commit":{"tree":{"sha":"b"*40}}}
        if route=="git/trees/"+"b"*40: return {"tree":[dict(type="tree",path="extensions",sha="c"*40)]}
        if route=="git/trees/"+"c"*40+"?recursive=1": return {"tree":self.nodes}
        return {"encoding":"base64","content":self.blobs[route.split("/")[-1]]}


class Extensions(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"runs.db"
        with db(self.path) as conn:
            conn.executescript((ROOT/"db/schema.sql").read_text())
        self.dev=dict(id="dev",role="editor",token="developer")
        self.rev=dict(id="rev",role="reviewer",token="reviewer")
        self.admin=dict(id="admin",role="admin",token="administrator")
        self.intake=Intake(self.path,{"users":[self.dev,self.rev,self.admin]}, {}, "")
        self.git=GitObjects()
        self.spec=dict(repo="https://github.com/acme/review",kind="skill",directory="extensions",name="review")
        self.job=dict(run_id="run-one",attempt=1,lease_id="lease")

    def command(self,action,body,user=None):
        return catalog(self.path,"POST",action,body,user or self.dev,self.git.get)

    def select(self,spec,user=None):
        ext=self.command("import",spec,user)["id"]
        self.command("select",dict(id=ext,enabled=True))
        return ext

    def start(self):
        run=dict(template_id="hermes-coding",cursor=0,workflow={"steps":[
            {"name":"Implement the change","adapter":"hermes-coding","instruction":"PRIVATE"}]},status="running",attempt=1,lease=dict(id="lease",expires_at=time.time()+90))
        with db(self.path) as c:
            c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",("run-one","dev","rev","central","running",int(time.time()),0,json.dumps(run)))

    def test_file_only_profile_still_loads_observer(self):
        self.start()
        with execution_context(self.path, self.job, {"toolsets": "file"}) as profile:
            self.assertEqual(profile["toolsets"], "file")
            config = json.loads((Path(profile["bundle"]) / "config.yaml").read_text())
            self.assertEqual(config["plugins"]["enabled"], ["flywheel-observer"])

    def test_three_packages_pin_once_across_edits_and_restarts(self):
        skill=self.select(self.spec)
        self.select(dict(self.spec,kind="mcp",entry="server.py"),self.admin)
        self.select(dict(self.spec,kind="plugin",toolset="calculator"),self.admin)
        self.start()
        self.git.revision="f"*40
        self.select(self.spec)
        self.command("select",dict(id=skill,enabled=False))
        self.assertEqual(sum(r["enabled"] for r in catalog(self.path,"GET","",{},self.dev)),3)
        profile=dict(base_url="http://model",model="fixture")
        for _ in range(2):
            with execution_context(self.path,self.job,profile) as p:
                root=Path(p["bundle"])
                config=json.loads((root/"config.yaml").read_text())
                self.assertEqual(config["mcp_servers"]["fw_review"]["args"],["/opt/flywheel-extensions/mcp/review/server.py"])
                self.assertIn("review",config["plugins"]["enabled"])
                self.assertIn("review",(root/"skills/review/SKILL.md").read_text())
                self.assertTrue((root/"plugins/flywheel-observer/__init__.py").is_file())
                self.assertIn("mcp-fw_review",p["toolsets"])
                self.assertIn("calculator",p["toolsets"])
                self.assertIn(":/opt/flywheel-extensions:ro",mounts(p)[1])
                self.assertEqual(hermes_command(p,[])[0],"sh")
            self.assertFalse(root.exists())
        self.assertEqual({r["revision"] for r in activity(self.path,"run-one",self.rev)["extensions"]},{"a"*40})
        self.assertEqual(activity(self.path,"run-one",self.rev)["skills"],{})

    def test_private_credentials_and_permissions(self):
        with patch.dict(os.environ,{"FLYWHEEL_EXTENSION_GITHUB_REPOS":"acme/review","FLYWHEEL_EXTENSION_GITHUB_TOKEN":"fixture"}):
            self.select(self.spec)
            self.assertTrue(all("Authorization" not in h for h in self.git.headers))
            self.git.headers.clear()
            self.select(self.spec,self.admin)
            self.assertTrue(all(h["Authorization"]=="Bearer fixture" for h in self.git.headers))
        with self.assertRaises(PermissionError):
            self.command("import",dict(self.spec,kind="plugin"))
        with self.assertRaises(PermissionError):
            self.command("select",dict(id="x",enabled=True),self.rev)

    def test_github_folder_and_file_links(self):
        for url,kind in [("tree/feature/skills/extensions","skill"),
                         ("blob/feature/skills/extensions/SKILL.md","skill"),
                         ("blob/feature/skills/extensions/server.py","mcp")]:
            m,_=package(dict(repo="https://github.com/acme/review/"+url,name="review",kind=kind,
                             ref="feature/skills"),self.git.get)
            self.assertEqual(m[5],"extensions")
            self.assertEqual(m[6],"server.py" if kind=="mcp" else "")

    def test_invalid_origins_unsafe_trees_and_corrupted_content(self):
        for change in ({"repo":"https://other/acme/review"},{"directory":"a/../b"},{"name":"flywheel-observer"},
                       {"kind":"mcp","entry":"../main.py"}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                package(dict(self.spec,**change),self.git.get)
        self.git.nodes[0]["mode"]="120000"
        with self.assertRaisesRegex(ValueError,"ordinary"):
            package(self.spec,self.git.get)
        self.git.nodes[0]["mode"]="100644"
        self.git.blobs[self.git.nodes[0]["sha"]]="eA=="
        with self.assertRaisesRegex(ValueError,"verification"):
            package(self.spec,self.git.get)

    def test_only_metered_providers_report_zero_tokens(self):
        from runner import hermes_observer

        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        for source, expected in (("copilot", None), ("copilot-cli", None), ("chatgpt", 0), ("api", 0)):
            with self.subTest(source=source), patch.dict(os.environ, {"FLYWHEEL_MODEL_SOURCE": source}):
                with patch.object(hermes_observer, "emit") as receipt:
                    hermes_observer.model_end(api_request_id="request", usage=usage)
                for field in ("total", "input", "output"):
                    self.assertEqual(receipt.call_args.kwargs[field], expected)

    def test_worker_pipe_shows_live_calls_deduplicates_and_discards_payloads(self):
        self.start()
        guest = """
import sys
from runner import hermes_observer as plugin
callbacks = {}
class Context:
    def register_hook(self,key,fn): callbacks[key]=fn
plugin.register(Context())
callbacks['pre_api_request'](api_request_id='req',model='model-a',approx_input_tokens=82,message_count=3,tool_count=2,request_char_count=330,user_message='SECRET')
callbacks['pre_tool_call'](tool_name='read_file',tool_call_id='t',args={'path':'SECRET'})
input()
for _ in range(2):
    callbacks['post_api_request'](api_request_id='req',model='model-a',usage={'prompt_tokens':80,
        'output_tokens':15,'total_tokens':95,'cache_read_tokens':20,'reasoning_tokens':5})
    callbacks['post_tool_call'](tool_name='read_file',tool_call_id='t',duration_ms=13,status='success',result='SECRET')
    callbacks['on_skill_lifecycle'](action='loaded',skill_name='review',session_id='s',use_count=1)
callbacks['pre_auxiliary_call'](api_request_id='aux',model='model-b',approx_input_tokens=10)
callbacks['post_auxiliary_call'](api_request_id='aux',model='model-b',usage=None)
import json
for account in ('acct-1','bad account;DROP'):
    sys.stderr.write('FW_EVENT '+json.dumps({'id':'%032x'%len(account),'kind':'subscription','name':'claude',
        'account':account,'status':'error','http_status':429})+'\\n')
sys.stderr.write('unfiltered SECRET\\\\n'+'X'*5000+'\\\\n')
"""
        with telemetry_stream({"activity":(self.path,self.job)}) as err:
            with subprocess.Popen([sys.executable,"-c",guest],cwd=ROOT,stdin=subprocess.PIPE,stderr=err) as proc:
                try:
                    for _ in range(100):
                        before=activity(self.path,"run-one",self.dev)
                        if before["tools"]: break
                        time.sleep(.02)
                    self.assertEqual(before["tools"]["read_file"]["running"],1)
                    self.assertIsNone(before["usage"]["total"])
                finally:
                    proc.communicate(b"\n",timeout=10)
                self.assertEqual(proc.returncode,0)
        after=activity(self.path,"run-one",self.rev)
        self.assertEqual(after["usage"],dict(input=80,output=15,total=95,cached=20,cache_write=None,reasoning=5,
                                            estimate=92,calls=2,reported=1,failed=0))
        self.assertEqual(after["context"]["messages"],3)
        self.assertEqual(after["context"]["tools_offered"],2)
        self.assertEqual(after["context"]["request_chars"],330)
        self.assertEqual(after["skills"],{"review":1})
        self.assertEqual(after["tools"]["read_file"],dict(calls=1,failed=0,running=0,duration_ms=13))
        self.assertEqual(len(after["models"]),2)
        self.assertNotIn("SECRET",json.dumps(after))
        self.assertEqual([e["call"] for e in after["timeline"] if e["kind"].startswith("tool_")],[1,1])
        self.assertTrue(all(e["step"]==0 for e in after["timeline"]))
        self.assertNotIn("PRIVATE",json.dumps(after))
        subs=[e for e in after["timeline"] if e["kind"]=="subscription"]
        self.assertEqual([(e["name"],e.get("account"),e["http_status"]) for e in subs],
                         [("claude","acct-1",429),("claude",None,429)])
        self.assertNotIn("account",subs[1])
        self.assertTrue(after["observed"])
        with self.assertRaises(PermissionError):
            activity(self.path,"run-one",self.admin)
        with self.assertRaisesRegex(ValueError,"lease"):
            with execution_context(self.path,dict(self.job,attempt=2),{}): pass

    @unittest.skipUnless(os.getenv("FLYWHEEL_TEST_CODING_UI"),"requires Chromium and Playwright")
    def test_agent_hub_and_live_activity_in_browser(self):
        from playwright.sync_api import sync_playwright, expect
        from runner.activity import record
        from memory import metrics
        journal=self.path.with_name("context-metrics.sqlite")
        metrics.initialize(journal)
        with patch.dict(os.environ,{metrics.ENV:str(journal)}),metrics.retrieval("dev","sqlite","lookup") as m:
            m.update(hits=1,items=3,context_bytes=512)
        self.start()
        class Assets(BaseHTTPRequestHandler):
            def log_message(self,*args): pass
            def do_GET(self):
                if self.path=="/":
                    data = b"""<html><head><link rel="stylesheet" href="/style.css"></head><body><main></main><dialog open style="position:static;max-height:none"></dialog><button id="show-metrics">Metrics</button><script type="module">
import {mountHub} from '/assets/hub.js';
import {mountMetrics} from '/assets/metrics.js';
import {extensionCatalog,activityPanel,mountActivity} from '/assets/extensions.js';
async function api(path,body) {
 const r=await fetch('/api/'+path,{method:body?'POST':'GET',headers:{Authorization:'Bearer developer',
 'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});
 const data=await r.json();if(!r.ok)throw Error(data.error);return data;
}
const run={id:'run-one',template_id:'hermes-coding',status:'running'};
const esc=s=>String(s);
mountHub(document.querySelector('main'),{api,esc,icon:()=>'',editable:true,admin:false,extensionCatalog});
const dialog=document.querySelector('dialog');dialog.innerHTML=activityPanel(run);
mountActivity(dialog.firstElementChild,run,api,esc);
document.querySelector("#show-metrics").onclick=()=>{dialog.remove();mountMetrics(document.querySelector("main"),{api,esc,mountActivity});};
</script></body></html>"""
                    mime="text/html"
                elif self.path=="/style.css":
                    data=(ROOT/"ui/style.css").read_bytes();mime="text/css"
                elif self.path in ("/assets/hub.js","/assets/extensions.js","/assets/metrics.js"):
                    data=(ROOT/"ui"/self.path[1:]).read_bytes()
                    mime="text/javascript"
                else:
                    data=b"[]";mime="application/json"
                self.send_response(200);self.send_header("Content-Type",mime);self.end_headers()
                self.wfile.write(data)
        backend=ThreadingHTTPServer(("127.0.0.1",0),Assets)
        Thread(target=backend.serve_forever,daemon=True).start()
        self.addCleanup(backend.server_close);self.addCleanup(backend.shutdown)
        server=gateway(0,backend.server_port,self.intake)
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        with patch("runner.extensions.package",side_effect=lambda spec,get,**kw: package(spec,self.git.get,**kw)), sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=os.environ.get("FLYWHEEL_CHROMIUM"))
            page=browser.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            page.get_by_role("button",name="GitHub extensions").click()
            page.get_by_label("GitHub repository").fill("acme/review")
            page.get_by_label("Install name").fill("review")
            page.get_by_label("Package directory").fill("extensions")
            page.get_by_role("button",name="Import revision").click()
            page.get_by_role("button",name="Enable for my runs").click()
            expect(page.get_by_role("button",name="Disable")).to_be_visible()
            log = page.get_by_role("region",name="Activity in chronological order")
            page.get_by_text("Model and tool usage",exact=True).click()
            expect(page.get_by_text("No skill invocations recorded.")).to_be_visible()
            for n in range(85):
                record(self.path,self.job,"fixture",dict(kind="tool_start",id=f"{n:032x}",name="read_file"))
            expect(log).to_contain_text("Call 85",timeout=7000)
            page.get_by_role("button",name="Load earlier activity").click()
            expect(log.locator("li").first).to_contain_text("Call 1")
            log.evaluate("el=>el.scrollTop=80")
            expect(page.get_by_role("button",name="Jump to latest")).to_be_visible()
            record(self.path,self.job,"fixture",dict(kind="skill",id="a"*32,name="review"))
            record(self.path,self.job,"fixture",dict(kind="response",id="b"*32,name="model",status="ok",total=123))
            expect(log).to_contain_text("Loaded skill · review",timeout=7000)
            expect(log).to_contain_text("Implement the change")
            expect(log).to_contain_text("Received a model response · model")
            expect(page.get_by_text("review × 1")).to_be_visible(timeout=7000)
            self.assertLess(log.evaluate("el=>el.scrollTop"),100)
            page.get_by_role("button",name="Jump to latest").click()
            self.assertTrue(log.evaluate("el=>el.scrollHeight-el.clientHeight-el.scrollTop<12"))
            expect(page.locator("meter")).to_have_attribute("value","1")
            expect(page.locator(".ledger dd").first).to_have_text("123")
            page.get_by_role("button",name="Metrics",exact=True).click()
            expect(page.get_by_role("heading",name="Graph indexes")).to_be_visible()
            expect(page.get_by_text("512 B",exact=True).first).to_be_visible()
            expect(page.locator("[data-bin]")).to_have_count(24)
            expect(page.locator("[data-stats] .metric-stat").first.locator("dd").first).to_have_text("1")
            expect(page.locator("[data-outcomes] .metric-legend")).to_contain_text("100%")
            page.locator('[data-bin="0"]').focus()
            page.keyboard.press("End")
            expect(page.locator('[data-bin="23"]')).to_be_focused()
            page.get_by_label("Reporting window").select_option("168")
            expect(page.locator("[data-bin]")).to_have_count(28)
            expect(page.locator("[data-agent] .ledger dd").first).to_have_text("123")
            page.locator("[data-detail]").get_by_text("Model and tool usage",exact=True).click()
            expect(page.locator("[data-detail]").get_by_text("review × 1")).to_be_visible()
            browser.close()

    def test_paged_activity_keeps_call_numbers_and_checks_visibility(self):
        from runner.activity import record
        self.start()
        with db(self.path) as c:
            run = json.loads(c.execute("SELECT snapshot FROM runs").fetchone()[0])
            run["events"] = [dict(at=1,attempt=1,step=0,message="Private reviewer note"),
                             dict(at=2,attempt=1,step=0,message="Preparing the model input",phase="preparing_model_input")]
            c.execute("UPDATE runs SET snapshot=?",(json.dumps(run),))
        for n in range(83):
            record(self.path,self.job,"worker",dict(id=f"{n:032x}",kind="tool_start",name="read_file",step=19))
        latest = activity(self.path,"run-one",self.rev)
        self.assertEqual(len(latest["timeline"]),80)
        self.assertEqual(latest["timeline"][0]["call"],4)
        self.assertEqual(latest["timeline"][-1]["step"],0)
        self.assertNotIn("Private reviewer note",json.dumps(latest))
        older = activity(self.path,"run-one",self.dev,latest["before"])
        self.assertEqual([e["call"] for e in older["timeline"]],[1,2,3])
        self.assertIsNone(older["before"])
        self.assertIn("Private reviewer note",json.dumps(older))

    def test_gateway_requires_identity_and_checks_run_audience(self):
        self.start()
        server=gateway(0,0,self.intake)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base="http://127.0.0.1:"+str(server.server_port)+"/api/"
        for token,route,status in [("invalid","extensions",403),("reviewer","extensions",200),
                                   ("reviewer","runs/run-one/activity",200),("administrator","runs/run-one/activity",403)]:
            req=Request(base+route,headers={"Authorization":"Bearer "+token})
            if status==200:
                with urlopen(req) as response: self.assertEqual(response.status,200)
            else:
                with self.assertRaises(HTTPError) as ex: urlopen(req)
                self.assertEqual(ex.exception.code,status)


if __name__=="__main__":
    unittest.main()
