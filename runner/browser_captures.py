"""Private, immutable screenshots captured by the operator's browser worker."""
import base64
import hashlib
import json
import time

from intake.store import db
from runner.sessions import lease_matches

PREFIX = "browser-v1-"
SCHEMA = """CREATE TABLE IF NOT EXISTS browser_captures(
 run TEXT NOT NULL, attempt INTEGER NOT NULL, step INTEGER NOT NULL, id TEXT NOT NULL,
 metadata TEXT NOT NULL, png BLOB NOT NULL, PRIMARY KEY(run,attempt,step,id))"""


def save(path, job, metadata, png):
    if not png.startswith(b"\x89PNG\r\n\x1a\n") or len(png) > 512 * 1024:
        raise ValueError("Expected a PNG capture of at most 512 KiB")
    raw = json.dumps(metadata, sort_keys=True, separators=(",", ":"))
    key = PREFIX + hashlib.sha256(raw.encode() + b"\0" + png).hexdigest()
    with db(path) as c:
        row = c.execute("SELECT snapshot FROM runs WHERE id=?", (job["run_id"],)).fetchone()
        run = json.loads(row[0]) if row else {}
        lease = run.get("lease") or {}
        if (run.get("status") != "running" or run["attempt"] != job["attempt"]
                or run["workflow"]["steps"][run["cursor"]].get("adapter") != "browser"
                or lease.get("expires_at", 0) <= time.time()
                or not lease_matches(lease.get("id"), job.get("lease_id"))):
            raise PermissionError("Inactive browser worker lease")
        for route in run.get("check_routes", []):
            if route["attempt"] == run["attempt"] and route["step"] == run["cursor"] and route["revision"] != metadata["revision"]:
                raise ValueError("Browser capture does not match the scheduled Git revision")
        c.execute(SCHEMA)
        c.execute("INSERT OR IGNORE INTO browser_captures VALUES(?,?,?,?,?,?)",
                  (run["id"], run["attempt"], run["cursor"], key, raw, png))
    return key


def read(path, rid, key, user):
    with db(path, write=False) as c:
        row = c.execute("SELECT snapshot FROM runs WHERE id=?", (rid,)).fetchone()
        run = json.loads(row[0]) if row else {}
        owner = run.get("owner") == user["id"]
        reviewer = (run.get("reviewer") == user["id"] and run.get("status") == "review"
                    and user.get("role") in ("reviewer", "editor", "admin"))
        if not (owner or reviewer):
            raise PermissionError("Capture unavailable")
        allowed = {run["attempt"]}
        prior = run.get("revision_request")
        if prior and prior["cursor"] == run["cursor"]:
            allowed.add(prior["attempt"])
        for event in run["artifacts"]:
            if (event["artifact"].get("verification_id") == key
                    and (owner or event["attempt"] in allowed)):
                photo = c.execute("SELECT metadata,png FROM browser_captures WHERE run=? AND attempt=? AND step=? AND id=?",
                                  (rid, event["attempt"], event["step"], key)).fetchone()
                if photo:
                    return {**json.loads(photo["metadata"]),
                            "png":base64.b64encode(photo["png"]).decode("ascii")}
        raise PermissionError("Capture unavailable")
