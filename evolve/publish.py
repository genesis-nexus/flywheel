"""Publish one reviewed text resource and pin it in a new immutable workflow."""
from hashlib import sha256
import json
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request

from .workflow import write_json


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def publish(directory, template, index, hub, token):
    url = urlsplit(hub)
    if (url.username or url.password or url.path not in ("", "/") or url.query or url.fragment
            or not url.hostname or not token or not (url.scheme == "https" or
            (url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")))):
        raise ValueError("Use an HTTPS or loopback hub origin and the FLYWHEEL_HUB_TOKEN environment variable")

    def post(path, body):
        request = Request(hub.rstrip("/") + "/api/" + path, data=json.dumps(body).encode(),
                          headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with build_opener(NoRedirect).open(request, timeout=15) as response:
            return json.load(response)

    directory = Path(directory)
    report = json.loads((directory / "report.json").read_text())
    resource = json.loads((directory / "resource.json").read_text())
    expected = {"skill": "skill", "review": "prompt"}.get(report["mode"])
    if (not expected or report["passed"] is not True or resource["kind"] != expected
            or sha256(resource["body"].encode()).hexdigest() != report["winner"]["sha256"]):
        raise ValueError("Only a confirmed, unchanged resource may be published")
    workflow = json.loads(Path(template).read_text())
    if type(index) is not int or not 0 <= index < len(workflow["steps"]):
        raise ValueError("Choose a valid step index")
    step = workflow["steps"][index]
    if step["kind"] != "agent" or (expected == "skill" and len(step.get("skills", [])) >= 8):
        raise ValueError("Choose an agent step with room for this resource")
    receipt = directory / "published.json"
    if receipt.exists():
        raise ValueError("This run already has a publication receipt")
    res = post("resources", resource)
    record = dict(revision=res["revision"], hub=hub)
    write_json(receipt, record)
    if expected == "skill":
        step.setdefault("skills", []).append(res["revision"])
    else:
        step["prompt"] = res["revision"]
    write_json(directory / "pinned-template.json", workflow)
    record["template_id"] = post("templates", workflow)["id"]
    write_json(receipt, record)
    return record
