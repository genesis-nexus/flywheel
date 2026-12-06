"""Exercise the shipped board and outcome modules using FW01's authorized projections."""
import json
from pathlib import Path
import shutil
import unittest
from playwright.sync_api import expect, sync_playwright

ROOT=Path(__file__).resolve().parents[1]
VIEWS=json.loads((ROOT/"contracts/build-v1/examples/owner-views.json").read_text())


class Cards(unittest.TestCase):
    def test_paired_views(self):
        with sync_playwright() as pw:
            browser=pw.chromium.launch(executable_path=shutil.which("chromium") or None)
            for scope in ("central","local"):
                page=browser.new_page(viewport={"width":390 if scope=="local" else 1400,"height":820})
                def serve(route):
                    path=route.request.url.split(".test",1)[1].split("?")[0]
                    assets={"/intake-board.js":"intake/board.js","/assets/outcomes.js":"ui/assets/outcomes.js",
                            "/assets/extensions.js":"ui/assets/extensions.js","/intake-board.css":"intake/board.css"}
                    if path in assets:
                        return route.fulfill(path=str(ROOT/assets[path]),content_type="text/css" if path.endswith("css") else "text/javascript")
                    return route.fulfill(body=(ROOT/"intake/index.html").read_text().replace('src="/intake.js"','type="application/json"'),content_type="text/html")
                page.route("**/*",serve)
                page.goto("http://"+scope+".test/intake")
                page.evaluate("""async views=>{
                    const {createBoard}=await import('/intake-board.js');
                    document.querySelector('#workspace').hidden=false;
                    document.querySelector('#board-view').hidden=false;
                    window.rows=[{id:'CAL-7',title:'Weekend count',kind:'jira',label:'Build',lane:'active',build:views.needs_review}];
                    window.actor='reviewer-lee';
                    window.board=createBoard({intake:async()=>rows,api:async path=>{
                      if(actor==='build-owner' && path==='/api/builds/owned/events')return journal;
                      throw Error('Unexpected private history read')},
                        user:()=>({id:actor}),editor:()=>false,refreshLegacy:()=>{}});
                    await board.refresh();
                }""",VIEWS)
                page.locator('[data-task="CAL-7"].review').click()
                expect(page.locator(".build-evidence")).to_contain_text(VIEWS["needs_review"]["head_sha"])
                expect(page.get_by_role("button",name="Approve revision")).to_be_visible()
                expect(page.locator("#task-body a")).to_have_count(0)
                for key,lane in (("lost_receipt","blocked"),("changed_head","blocked"),("approved","done")):
                    page.evaluate("async v=>{rows[0].build=v;await board.refresh()}",VIEWS[key])
                    expect(page.locator('[data-task="CAL-7"].'+lane)).to_have_count(1)
                    expect(page.locator("#task-body")).to_contain_text(VIEWS[key]["operator_action"] or "approved")
                page.locator("#close-task").click()
                page.locator('[data-task="CAL-7"]').click()
                expect(page.locator("#task-body")).to_contain_text("Acceptance criteria")
                page.evaluate("async()=>{window.rows=[];await board.refresh()}")
                expect(page.locator("#task-detail")).not_to_be_visible()
                expect(page.locator("[data-task]")).to_have_count(0)
                page.evaluate("""async v=>{
                    window.actor='build-owner';
                    window.rows=[{id:'owner-build',owner:actor,kind:'jira',title:'Build change',lane:'active',
                      build:{...v,lane:'In progress',operation_id:'owned'}}];
                    window.journal=[{seq:1,attempt:1,kind:'progress',phase:'building'}];
                    await board.refresh();
                }""",VIEWS["needs_review"])
                page.locator('[data-task="owner-build"]').click()
                activity=page.get_by_role("region",name="Activity in chronological order")
                expect(activity).to_contain_text("Preparing the candidate change")
                page.evaluate("journal.push({seq:2,attempt:1,kind:'progress',phase:'validating'})")
                expect(activity).to_contain_text("Checking the candidate change",timeout=7000)
                page.locator("#close-task").click()
                page.evaluate("""async view=>{
                    const root=document.body.appendChild(document.createElement('div'));root.id='outcomes-test';
                    const {mountOutcomes}=await import('/assets/outcomes.js');
                    mountOutcomes(root,{api:async()=>({items:[{build:view}],repositories:[],total:1,page_size:50}),
                      esc:s=>String(s),icon:()=>'',stamp:()=>'',inspect:()=>{}});
                }""",VIEWS["changed_head"])
                page.locator("#outcomes-test summary").click()
                expect(page.locator("#outcomes-test .build-evidence")).to_contain_text(VIEWS["changed_head"]["operator_action"])
                page.close()
            browser.close()


if __name__=="__main__":
    unittest.main()
