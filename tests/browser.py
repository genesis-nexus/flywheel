"""Browser regressions for the paired consoles and the standalone preview."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright


def verify(project_root, local, hub, tokens):
    with sync_playwright() as playwright, tempfile.TemporaryDirectory() as tmp:
        browser = playwright.chromium.launch(executable_path=os.environ.get("FLYWHEEL_CHROMIUM"))
        editor = browser.new_page(viewport={"width": 1440, "height": 900})
        reviewer = browser.new_page()
        errors = []
        for page in (editor, reviewer):
            page.on("pageerror", lambda error: errors.append(str(error)))

        editor.goto(local + "/#token=" + tokens["editor"])
        editor.get_by_role("button", name="Agent Hub", exact=True).click()
        editor.get_by_role("button", name="New prompt", exact=True).click()
        editor.get_by_label("Name", exact=True).fill("Release summary")
        editor.get_by_label("Prompt text").fill("Summarize release evidence.")
        editor.get_by_role("button", name="Save revision").click()
        expect(editor.get_by_role("heading", name="Release summary")).to_be_visible()
        editor.get_by_role("button", name="Skills", exact=True).click()
        expect(editor.get_by_role("heading", name="Review checklist")).to_be_visible()
        editor.get_by_role("button", name="Workflows", exact=True).click()
        editor.get_by_role("button", name="Customize", exact=True).click()
        picker = editor.get_by_label("Agent runtime", exact=True)
        for runtime in ("hermes", "pi", "opencode", "demo"):
            picker.select_option(runtime)
            expect(picker).to_have_value(runtime)
        editor.get_by_text("Prompts and skills", exact=True).click()
        editor.get_by_label("Managed prompt").select_option(label="Release summary (v1)")
        editor.get_by_label("Review checklist (v1)").check()
        editor.get_by_label("Workflow name", exact=True).fill("Browser verification")
        rows = editor.locator(".design-step")
        editor.locator("button[data-kind=agent]").drag_to(rows.nth(1), target_position={"x": 40, "y": 2})
        expect(rows).to_have_count(4)
        editor.get_by_label("Step name", exact=True).fill("Prepare release memo")
        editor.locator("button[data-move='1']").drag_to(rows.last, target_position={"x": 40, "y": 48})
        expect(rows.last).to_contain_text("Prepare release memo")
        editor.get_by_role("button", name="Move step 4 up", exact=True).click()
        editor.get_by_text("Workflow settings", exact=True).click()
        editor.get_by_label("Workflow memory", exact=True).select_option("on")
        editor.get_by_role("button", name="JSON", exact=True).click()
        definition = json.loads(editor.get_by_label("Workflow definition").input_value())
        assert [s["kind"] for s in definition["steps"]] == ["agent", "evaluate", "agent", "approval"]
        assert definition["memory"] is True
        assert definition["steps"][0]["prompt"]
        assert definition["steps"][0]["skills"] == ["skill-review-v1"]
        assert definition["steps"][definition["rework_from"]]["name"] == "Prepare change proposal"
        editor.get_by_role("button", name="Canvas", exact=True).click()
        editor.get_by_role("button", name="Save template", exact=True).click()
        expect(editor.locator("#selected-name")).to_have_text("Browser verification")
        editor.get_by_role("button", name="Configure run").click()
        editor.get_by_label("Run brief").fill("Review the release memo")
        editor.locator("select[name=reviewer]").select_option("reviewer")
        editor.get_by_role("button", name="Start run", exact=True).click()
        expect(editor.locator(".detail .pill")).to_have_text("Needs review", timeout=20000)
        editor.get_by_role("button", name="Close dialog").click()

        editor.get_by_role("button", name="Outcomes", exact=True).click()
        editor.locator('.repo-option[href="#/outcomes/example/widgets"]').click()
        editor.get_by_role("link", name="example/widgets#7", exact=True).click()
        expect(editor.locator(".results-top h2")).to_have_text("example/widgets#7")
        assert editor.url.endswith("#/outcomes/example/widgets/pull/7")
        expect(editor.get_by_role("link", name="Open PR")).to_have_attribute("href", "https://github.com/example/widgets/pull/7")
        editor.reload()
        expect(editor.locator(".outcome-row")).to_have_count(1)
        editor.get_by_role("button", name="View evidence").click()
        expect(editor.locator("details.artifact").first).to_have_attribute("open", "")
        editor.get_by_role("button", name="Close dialog").click()

        reviewer.goto(hub + "/#token=" + tokens["reviewer"])
        expect(reviewer.get_by_role("button", name="Outcomes", exact=True)).to_be_visible()
        reviewer.goto(hub + "/#/outcomes/example/widgets/pull/7")
        expect(reviewer.locator(".outcome-empty")).to_be_visible()
        reviewer.goto(hub + "/#/approvals")
        reviewer.get_by_role("button", name="Review outcome").first.click()
        reviewer.get_by_role("button", name="Approve", exact=True).click()
        expect(reviewer.locator("#modal")).not_to_be_visible()

        stranger = browser.new_page()
        stranger.goto(hub + "/#token=" + tokens["stranger"])
        expect(stranger.get_by_role("button", name="Outcomes", exact=True)).to_be_visible()
        stranger.goto(hub + "/#/outcomes/example/widgets/pull/7")
        expect(stranger.locator(".outcome-empty")).to_be_visible()
        expect(stranger.locator(".outcome-row")).to_have_count(0)

        editor.set_viewport_size({"width": 820, "height": 900})
        expect(editor.get_by_role("button", name="Workspace account")).to_be_in_viewport()
        assert editor.evaluate("document.documentElement.scrollWidth <= innerWidth")

        editor.set_viewport_size({"width": 390, "height": 844})
        editor.get_by_role("button", name="Outcomes", exact=True).click()
        editor.get_by_label("Repository", exact=True).select_option("example/widgets")
        expect(editor.locator(".results-top h2")).to_have_text("example/widgets")
        assert editor.evaluate("document.documentElement.scrollWidth <= innerWidth")
        preview = Path(tmp) / "Flywheel-Preview.html"
        subprocess.run([sys.executable, str(project_root / "scripts/preview.py"), str(preview)], check=True)
        editor.goto(preview.as_uri() + "#/outcomes/tencent/loopforge")
        expect(editor.locator(".outcome-row")).to_have_count(1)
        editor.get_by_role("button", name="View evidence").click()
        expect(editor.locator("details.artifact").first).to_contain_text("Public pull request")
        editor.get_by_role("button", name="Close dialog").click()
        editor.get_by_role("button", name="Workflows", exact=True).click()
        editor.locator("button[data-page=Approvals]").click()
        editor.get_by_role("button", name="Review outcome").first.click()
        expect(editor.locator(".review-comparison")).to_have_count(0)
        editor.get_by_label("Reviewer note").fill("Include the release checklist")
        editor.get_by_role("button", name="Request changes").click()
        comparison = editor.locator(".review-comparison")
        expect(comparison).to_contain_text("Attempt 1 → 2")
        expect(comparison).to_contain_text("Include the release checklist")
        comparison.locator("summary").first.click()
        expect(comparison.locator("details[open] pre")).to_contain_text("+ ")
        editor.get_by_role("button", name="Close dialog").click()
        editor.get_by_role("button", name="Workflows", exact=True).click()
        editor.get_by_role("button", name="Create workflow").click()
        editor.get_by_label("Workflow name", exact=True).fill("Mobile designer")
        editor.get_by_role("button", name="Add approval step").click()
        editor.get_by_role("button", name="Save template", exact=True).click()
        expect(editor.locator("#selected-name")).to_have_text("Mobile designer")
        assert not errors, errors
        browser.close()
