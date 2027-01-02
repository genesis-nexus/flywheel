"""Optional tests-only draft publication for an explicitly configured service reviewer."""
import hashlib
import json
import time
import subprocess
from urllib.request import Request,urlopen
from intake.store import db
from runner.sessions import Conflict,evidence_id


def decide(hub,bot,rid,attempt,cursor):
    command=dict(attempt=attempt,cursor=cursor,decision="approve",note="Independent tests passed under the pinned tests-only policy.")
    request=Request(hub+"/api/runs/"+rid+"/decision",json.dumps(command).encode(),
                    headers={"Authorization":"Bearer "+bot["token"],"Content-Type":"application/json"})
    with urlopen(request,timeout=10) as response:
        return json.load(response)


def tick(path,hub,bot,publisher,decision=decide):
    with db(path,write=False) as c:
        rows=c.execute("""SELECT r.id,r.snapshot,a.candidate,a.body_hash FROM runs r
            JOIN organization_runs b ON b.run=r.id JOIN coding_attempts a ON a.run=r.id
              AND a.attempt=json_extract(r.snapshot,'$.attempt')
            LEFT JOIN coding_publications p ON p.run=r.id LEFT JOIN organization_publish_retry q ON q.run=r.id
            WHERE json_extract(b.policy,'$.approvals')=0 AND json_extract(r.snapshot,'$.template_id')='hermes-coding'
            AND r.reviewer=? AND r.status IN ('review','completed') AND p.number IS NULL AND a.candidate IS NOT NULL
            AND (q.run IS NULL OR (q.terminal=0 AND q.due<=?)) ORDER BY r.created LIMIT 5""",
            (bot["id"],int(time.time()))).fetchall()
    for row in rows:
        rid=row["id"];run=json.loads(row["snapshot"]);candidate=json.loads(row["candidate"])
        try:
            latest=run["artifacts"][-1] if run["artifacts"] else {}
            artifact=latest.get("artifact",{})
            if (candidate.get("passed") is not True or candidate.get("exit_code")!=0
                    or latest.get("attempt")!=run["attempt"] or not (artifact.get("tests_passed") is True or artifact.get("patch_verified") is True)
                    or evidence_id(candidate)!=artifact.get("verification_id")
                    or candidate.get("repository")!=publisher.cfg["repository"]
                    or candidate.get("base_branch")!=publisher.cfg["base_branch"]
                    or hashlib.sha256(artifact.get("body","").encode()).hexdigest()!=row["body_hash"]):
                raise Conflict("The verified candidate changed")
            if run["status"]=="review":
                decision(hub,bot,rid,run["attempt"],run["cursor"])
            publisher.publish(rid,bot,run["attempt"],candidate["digest"])
            with db(path) as c:c.execute("DELETE FROM organization_publish_retry WHERE run=?",(rid,))
        except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as exc:
            terminal=isinstance(exc,(Conflict,PermissionError))
            with db(path) as c:
                c.execute("""INSERT INTO organization_publish_retry VALUES(?,1,?,?,?)
                    ON CONFLICT(run) DO UPDATE SET attempts=attempts+1,terminal=excluded.terminal,
                    due=?+min(3600,30*(1 << min(7,attempts))),error=excluded.error""",
                    (rid,int(time.time())+30,terminal,"Review or re-pin the candidate" if terminal else
                     "Publication unconfirmed; reconciliation scheduled",int(time.time())))


def run(path,hub,bot,publisher,stop):
    while not stop.wait(3):
        try:
            tick(path,hub,bot,publisher)
        except Exception:
            # A temporary hub/database failure must not stop servicing later runs.
            if stop.wait(10):
                return
