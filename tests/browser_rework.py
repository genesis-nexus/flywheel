"""Pilot visual rework through the real worker, gateway and reviewer console."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from playwright.sync_api import expect, sync_playwright
from smoke import BIN, ROOT, port


def pilot(tmp):
    checkout = tmp / "checkout"
    (checkout / "examples").mkdir(parents=True)
    git = ["git", "-C", str(checkout)]
    subprocess.run([*git, "init", "-q"], check=True)
    original = (ROOT / "examples/acceptance.html").read_text()

    def revision(status, button):
        style = f"<style>[role=status]{{opacity:{status};background:#ff00ff}} button{{background:{button}}}</style>"
        (checkout / "examples/acceptance.html").write_text(original.replace("</html>", style + "</html>"))
        subprocess.run([*git, "add", "."], check=True)
        subprocess.run([*git, "-c", "user.name=Pilot", "-c", "user.email=pilot@example.test",
                        "commit", "-qm", "Update form styles"], check=True)
        return subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()

    first = revision(0, "#ffff00")
    state = tmp / "state"
    ports = set()
    while len(ports) < 3:
        ports.add(port())
    central, local, adapter = ports
    hub = f"http://127.0.0.1:{central}"
    command = [sys.executable, "-c", "from pathlib import Path;from scripts import dev;"
               "import sys;dev.STATE=Path(sys.argv.pop(1));dev.main()", str(state),
               "--bin", str(BIN), "--with-browser", "--trusted-host-fixtures",
               "--hub-port", str(central), "--local-port", str(local), "--adapter-port", str(adapter)]
    with open(tmp / "launcher.log", "w") as log:
        proc = subprocess.Popen(command, env={**os.environ, "FLYWHEEL_BROWSER_CHECKOUT":str(checkout),
                              "FLYWHEEL_BROWSER_BASE":first},
                                cwd=ROOT, stdout=log, stderr=log)
        try:
            for _ in range(100):
                try:
                    with urlopen(hub + "/mode", timeout=1):
                        break
                except OSError:
                    if proc.poll() is not None:
                        raise RuntimeError("Launcher exited")
                    time.sleep(.1)
            tokens = json.loads((state / "dev-credentials.json").read_text())

            def request(path, user, payload=None):
                req = Request(hub + "/api/" + path, headers={"Authorization":"Bearer " + tokens[user],
                              "Content-Type":"application/json"}, data=None if payload is None else json.dumps(payload).encode())
                with urlopen(req, timeout=10) as response:
                    return json.load(response)

            run = request("runs", "developer", dict(template_id="browser", reviewer="reviewer",
                          brief="Make the confirmation visible and the submit button green.", target="central"))
            rid = run["id"]

            def ready(n):
                for _ in range(160):
                    result = request("runs/" + rid, "developer")
                    if result["status"] == "review" and result["attempt"] == n:
                        return result
                    if result["status"] in ("failed", "budget_blocked", "rejected"):
                        raise AssertionError((result["status"], result["events"][-3:]))
                    time.sleep(.2)
                raise AssertionError("Timed out waiting for review")

            def denied(path, user):
                try:
                    request(path, user)
                except HTTPError as error:
                    assert error.code == 403, error.code
                else:
                    raise AssertionError("Private capture was readable")

            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("FLYWHEEL_CHROMIUM"))
                reviewer = browser.new_page()
                reviewer.goto(hub + "/#token=" + tokens["reviewer"])

                def inspect(n, revisions):
                    result = ready(n)
                    reviewer.goto(hub + "/#/approvals")
                    reviewer.get_by_role("button", name="Review outcome").first.click()
                    reviewer.get_by_role("button", name="View browser evidence").click()
                    photos = reviewer.locator(".capture-review figure")
                    expect(photos).to_have_count(len(revisions))
                    for figure, sha in zip(photos.all(), revisions):
                        expect(figure).to_contain_text(sha)
                    sizes = photos.locator("img").evaluate_all(
                        "async images => Promise.all(images.map(async image => {await image.decode();return image.naturalWidth}))")
                    assert sizes == [960] * len(revisions)
                    return result

                one = inspect(1, [first])
                capture = "browser-captures/" + rid + "/" + one["artifacts"][0]["artifact"]["verification_id"]
                denied(capture, "viewer")
                denied(capture, "operator")
                second = revision(1, "#ffff00")
                note = reviewer.get_by_label("Reviewer note")
                note.fill("Show the confirmation and make the submit button green.")
                reviewer.get_by_role("button", name="Request changes").click()
                inspect(2, [first, second])
                expect(reviewer.locator(".review-comparison")).to_contain_text("make the submit button green")
                # Count colored pixels on the actual displayed captures to check the unresolved note.
                def colors(color):
                    return reviewer.locator(".capture-review img").evaluate_all("""(images, rgb) => images.map(img => {
                        const c = document.createElement('canvas'); c.width=img.naturalWidth;c.height=img.naturalHeight;
                        const ctx=c.getContext('2d');ctx.drawImage(img,0,0);
                        const p=ctx.getImageData(0,0,c.width,c.height).data;let count=0;
                        for(let i=0;i<p.length;i+=4) if(p[i]===rgb[0] && p[i+1]===rgb[1] && p[i+2]===rgb[2]) count++;
                        return count;
                    })""", color)
                assert colors([255,0,255])[0] == 0 and colors([255,0,255])[1] > 100
                assert all(x > 100 for x in colors([255,255,0]))
                third = revision(1, "#008000")
                note.fill("The button is still yellow. Make it green.")
                reviewer.get_by_role("button", name="Request changes").click()
                inspect(3, [second, third])
                assert colors([0,128,0])[0] == 0 and colors([0,128,0])[1] > 100
                denied(capture, "reviewer")
                reviewer.get_by_role("button", name="Approve", exact=True).click()
                expect(reviewer.locator("#modal")).not_to_be_visible()
                assert request("runs/" + rid, "developer")["status"] == "completed"
                denied(capture, "reviewer")
                assert request(capture, "developer")["revision"] == first
                # Compare against the first commit. A documentation edit should reach review without a browser lease.
                subprocess.run([*git, "switch", "-qc", "docs-only", first], check=True)
                (checkout / "README.md").write_text("Record the release procedure.\n")
                subprocess.run([*git, "add", "README.md"], check=True)
                subprocess.run([*git, "-c", "user.name=Pilot", "-c", "user.email=pilot@example.test",
                                "commit", "-qm", "Document the release"], check=True)
                def launch_conditional(brief):
                    return request("runs", "developer", dict(template_id="browser-changes",
                                   reviewer="reviewer", brief=brief, target="central"))["id"]
                rid = launch_conditional("Document the release procedure.")
                docs = ready(1)
                assert [e["step"] for e in docs["artifacts"]] == [0]
                assert docs["check_routes"][0]["reason"] == "skipped"
                reviewer.goto(hub + "/#/approvals")
                reviewer.get_by_role("button", name="Review outcome").first.click()
                expect(reviewer.get_by_text("No watched path changed", exact=False).first).to_be_visible()
                expect(reviewer.get_by_role("button", name="Retry browser check on this revision")).to_have_count(0)
                reviewer.get_by_role("button", name="Approve", exact=True).click()
                expect(reviewer.locator("#modal")).not_to_be_visible()
                assert request("runs/" + rid, "developer")["status"] == "completed"

                candidate = revision(1, "#ffff00")
                rid = launch_conditional("Show a visible confirmation and make the submit button green.")
                initial = inspect(1, [candidate])
                assert initial["check_routes"][0]["reason"] == "matched"
                fixed = revision(1, "#008000")
                note.fill("Repeat the browser check on the reviewed commit.")
                reviewer.get_by_role("button", name="Retry browser check on this revision").click()
                retried = inspect(2, [candidate, candidate])
                assert [e["step"] for e in retried["artifacts"] if e["attempt"] == 2] == [1]
                assert retried["check_routes"][-1]["source_attempt"] == 1
                assert all(n > 100 for n in colors([255,255,0]))
                note.fill("Pick up the button color correction.")
                reviewer.get_by_role("button", name="Request changes").click()
                revised = inspect(3, [candidate, fixed])
                assert [e["step"] for e in revised["artifacts"] if e["attempt"] == 3] == [0, 1]
                assert colors([0,128,0])[0] == 0 and colors([0,128,0])[1] > 100
                reviewer.get_by_role("button", name="Approve", exact=True).click()
                expect(reviewer.locator("#modal")).not_to_be_visible()
                assert request("runs/" + rid, "developer")["status"] == "completed"
                browser.close()
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
            proc.wait(timeout=20)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        pilot(Path(folder))
    print("PASS: three pinned browser attempts, unresolved color, approval and capture access")
