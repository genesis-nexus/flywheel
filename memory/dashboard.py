"""Join authenticated run accounting with the owner's memory measurements."""
import http.client
import json
from urllib.parse import urlsplit

from intake.store import db
from . import metrics


def inventory(service,owner):
    if not service:
        return {"status":"disabled"}
    origin = urlsplit(service["FLYWHEEL_MEMORY_URL"])
    if origin.scheme!="http" or origin.hostname not in ("127.0.0.1","localhost","::1"):
        return {"status":"unavailable"}
    client = http.client.HTTPConnection(origin.hostname,origin.port,timeout=3)
    try:
        client.request("POST","/metrics",json.dumps({"owner":owner}),{
            "Authorization":"Bearer "+service["FLYWHEEL_MEMORY_TOKEN"],"Content-Type":"application/json"})
        response = client.getresponse()
        if response.status==200:
            fields = json.loads(response.read(4096))
            keys = ("active","retired","embedded","note_bytes","vector_bytes")
            if isinstance(fields,dict) and all(type(fields.get(k)) is int and fields[k]>=0 for k in keys):
                return {"status":"available",**{k:fields[k] for k in keys}}
    except (OSError,ValueError,http.client.HTTPException):
        pass
    finally:
        client.close()
    return {"status":"unavailable"}


def dashboard(hub,journal,service,user,hours):
    owner=user["id"]
    result=metrics.report(journal,owner,hours)
    with db(hub,write=False) as c:
        # Anchor bins to the same reporting window as the context journal.
        # The run inspector below is capped independently from these totals.
        interval = {24:3600,168:6*3600,720:24*3600}[hours]
        result["run_interval"] = interval
        result["run_activity"] = [dict(row) for row in c.execute("""
            SELECT (created - :since) / :interval AS bucket, status, count(*) AS runs
            FROM runs WHERE (owner=:owner OR reviewer=:owner) AND created BETWEEN :since AND :until
            GROUP BY bucket,status ORDER BY bucket,status""",
            dict(since=result["since"],until=result["until"],owner=owner,interval=interval))]
        result["runs"]=[dict(r) for r in c.execute("""SELECT id,status,created,
            json_extract(snapshot,'$.template_id') AS template_id FROM runs
            WHERE (owner=? OR reviewer=?) AND template_id IN ('hermes-coding','hermes-pr-review')
            ORDER BY created DESC,id DESC LIMIT 100""",(owner,owner))]
        result["staged"]=c.execute("SELECT count(*) FROM workflow_memory_outbox WHERE owner=?",(owner,)).fetchone()[0]
        result["agent"]=dict(c.execute("""WITH calls AS (
            SELECT CASE WHEN a.kind IN ('request','response') THEN 'model'
                        WHEN a.kind IN ('tool_start','tool_end') THEN 'tool' ELSE a.kind END AS category,
                   max(CASE WHEN kind='response' THEN json_extract(payload,'$.total') END) AS tokens,
                   max(CASE WHEN kind='request' THEN json_extract(payload,'$.estimate') END) AS estimated,
                   max(CASE WHEN kind='response' THEN json_extract(payload,'$.input') END) AS input_tokens,
                   max(CASE WHEN kind='response' THEN json_extract(payload,'$.output') END) AS output_tokens
            FROM hermes_activity a JOIN runs r ON r.id=a.run
            WHERE (r.owner=? OR r.reviewer=?) AND a.at>=? AND a.at<=?
            GROUP BY a.run,a.attempt,a.source,a.event,category)
            SELECT count(*) FILTER (WHERE category='model') AS requests,count(tokens) AS reported,
                   sum(tokens) AS tokens,sum(estimated) AS estimated,sum(input_tokens) AS input_tokens,
                   sum(output_tokens) AS output_tokens,count(*) FILTER (WHERE category='tool') AS tools,
                   count(*) FILTER (WHERE category='skill') AS skills,
                   count(*) FILTER (WHERE category='limit') AS limited FROM calls""",
            (owner,owner,result["since"],result["until"])).fetchone())
    result["lessons"]=inventory(service,owner)
    return result
