"""Install pinned packages in a private worker bundle and persist bounded Hermes receipts."""
import base64
from collections import Counter, deque
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import threading
import time
import uuid

from intake.store import db
from .extensions import FIELDS
from .sessions import lease_matches

HOME_SIZES = ("session_db_bytes","session_wal_bytes","memory_note_bytes","user_note_bytes")
METRICS = ("input","output","total","cached","cache_write","reasoning")
KINDS = ("observer","request","response","tool_start","tool_end","skill","subscription")
TOKEN = re.compile(r"[A-Za-z0-9_./:@+-]{1,128}")


def active_run(conn,job):
    row = conn.execute("SELECT snapshot FROM runs WHERE id=?",(job["run_id"],)).fetchone()
    r = json.loads(row[0]) if row else {}
    lease = r.get("lease") or {}
    if (r.get("status")=="running" and r.get("attempt")==job["attempt"]
            and lease.get("expires_at",0)>time.time() and lease_matches(lease.get("id"),job["lease_id"])):
        return r


@contextmanager
def execution_context(path,job,profile):
    if path is None:
        yield profile
        return
    with db(path,write=False) as c:
        if not active_run(c,job):
            raise ValueError("This worker lease is no longer active")
        packages = c.execute("""SELECT e.* FROM hermes_extensions e JOIN hermes_run_extensions p
                               ON p.extension=e.id WHERE p.run=? ORDER BY e.name""",(job["run_id"],)).fetchall()
    with tempfile.TemporaryDirectory(prefix="flywheel-extensions-") as tmp:
        root = Path(tmp)/"bundle"
        plugins = ["flywheel-observer"]
        # Allow a clean canary profile to exercise file tools without the default skills toolset.
        tools = ["file"] if profile.get("toolsets") == "file" else ["file", "skills"]
        servers = {}
        for folder in ("plugins/flywheel-observer","skills","mcp"):
            (root/folder).mkdir(parents=True)
        observer = root/"plugins/flywheel-observer"
        (observer/"plugin.yaml").write_text("name: flywheel-observer\nversion: 1.0.0\ndescription: Flywheel run activity\n")
        (observer/"__init__.py").write_bytes(Path(__file__).with_name("hermes_observer.py").read_bytes())
        for row in packages:
            kind,name = row["kind"],row["name"]
            dest = root/{"skill":"skills","plugin":"plugins","mcp":"mcp"}[kind]/name
            for rel, data in json.loads(row["bundle"]).items():
                file = dest/rel
                file.parent.mkdir(parents=True,exist_ok=True)
                file.write_bytes(base64.b64decode(data["content"],validate=True))
                file.chmod(0o755 if data["executable"] else 0o644)
            if kind=="plugin":
                plugins.append(name)
                if row["toolset"]:
                    tools.append(row["toolset"])
            if kind=="mcp":
                key = "fw_"+name
                servers[key] = {"command":"python3" if row["entry"].endswith(".py") else "node",
                                "args":["/opt/flywheel-extensions/mcp/"+name+"/"+row["entry"]]}
                tools.append("mcp-"+key)
        (root/"config.yaml").write_text(json.dumps({"plugins":{"enabled":plugins},"mcp_servers":servers}))
        for item in [root,*root.rglob("*")]:
            item.chmod(0o755 if item.is_dir() or item.stat().st_mode & 0o111 else 0o644)
        yield dict(profile, bundle=str(root), has_extensions=bool(packages), toolsets=",".join(dict.fromkeys(tools)), activity=(path,job))


def mounts(profile):
    if "bundle" not in profile:
        return []
    return ["--volume",profile["bundle"]+":/opt/flywheel-extensions:ro",
            "--env","FLYWHEEL_CONTAINER_OBSERVER=1",
            "--env","FLYWHEEL_MODEL_SOURCE="+profile.get("subscription",{}).get("provider","api")]


def record(path,job,source,msg):
    if not isinstance(msg,dict) or msg.get("kind") not in KINDS or not isinstance(msg.get("id"),str) or not re.fullmatch("[0-9a-f]{32,64}",msg["id"]):
        return
    kind = msg["kind"]
    data = {}
    if isinstance(msg.get("name"),str) and TOKEN.fullmatch(msg["name"]):
        data["name"] = msg["name"]
    if msg.get("status") in ("ok","success","error","blocked","failed","cancelled","timeout","unknown"):
        data["status"] = msg["status"]
    if kind == "subscription" and type(msg.get("http_status")) is int and 100 <= msg["http_status"] <= 599:
        data["http_status"] = msg["http_status"]
    for k in {"request":("estimate","messages","tools_offered","request_chars",*HOME_SIZES),"response":METRICS,"tool_end":("duration",)}.get(kind,()):
        if type(msg.get(k)) is int and 0<=msg[k]<10**12:
            data[k] = msg[k]
    with db(path) as c:
        run = active_run(c,job)
        if run:
            if "cursor" in run:
                data["step"] = run["cursor"]
            c.execute("INSERT OR IGNORE INTO hermes_activity VALUES(?,?,?,?,?,?,?)",
                      (job["run_id"],job["attempt"],source,msg["id"],kind,time.time(),json.dumps(data)))


@contextmanager
def telemetry_stream(profile):
    if "activity" not in profile:
        yield subprocess.DEVNULL
        return
    read_fd,write_fd = os.pipe()
    source = uuid.uuid4().hex
    path,job = profile["activity"]
    def drain():
        with os.fdopen(read_fd,"rb") as stream:
            count = 0
            while line := stream.readline(4096):
                if not line.endswith(b"\n"):
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(4096)
                    continue
                if not line.startswith(b"FW_EVENT ") or count>=4096:
                    continue
                try:
                    msg = json.loads(line[9:])
                    record(path,job,source,msg)
                    count += 1
                    if count==4096:
                        with db(path) as c:
                            if active_run(c,job):
                                c.execute("INSERT OR IGNORE INTO hermes_activity VALUES(?,?,?,?,?,?,?)",
                                          (job["run_id"],job["attempt"],source,"limit","limit",time.time(),"{}"))
                except (ValueError,TypeError):
                    continue
    thread = threading.Thread(target=drain,daemon=True)
    thread.start()
    try:
        yield write_fd
    finally:
        os.close(write_fd)
        thread.join()


def activity(path,rid,user,before=None):
    with db(path,write=False) as c:
        run = c.execute("SELECT owner,reviewer,snapshot FROM runs WHERE id=?",(rid,)).fetchone()
        if not run or user["id"] not in (run["owner"],run["reviewer"]):
            raise PermissionError("Run activity is available to its owner and reviewer")
        snapshot = json.loads(run["snapshot"])
        steps = [{k:step[k] for k in ("name","kind","adapter") if k in step}
                 for step in snapshot.get("workflow",{}).get("steps",[])]
        events = snapshot.get("events",[])
        if user["id"] != run["owner"]:
            events = [e for e in events if e.get("phase") and e.get("attempt")==snapshot.get("attempt")]
        phases = []
        if snapshot.get("template_id")=="hermes-coding" and c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='coding_events'").fetchone():
            phases = [dict(r) for r in c.execute("""SELECT at,attempt,message FROM coding_events
                      WHERE run=? AND kind='phase' ORDER BY id""",(rid,))]
        pins = [dict(r) for r in c.execute(f"""SELECT {FIELDS} FROM hermes_extensions e
                    JOIN hermes_run_extensions p ON p.extension=e.id WHERE p.run=? ORDER BY e.kind,e.name""",(rid,))]
        rows = c.execute("SELECT * FROM hermes_activity WHERE run=? ORDER BY rowid",(rid,)).fetchall()
    calls,tools,skills = {},{},{}
    timeline = deque(maxlen=81)
    tool_counts = Counter()
    for seq,row in enumerate(rows,1):
        data = json.loads(row["payload"])
        key = (row["attempt"],row["source"],row["event"])
        kind = row["kind"]
        if kind in ("request","response"):
            call = calls.setdefault(key,{"attempt":row["attempt"],"status":"pending"})
            call.update(data)
        elif kind in ("tool_start","tool_end"):
            if key not in tools:
                group = (row["attempt"],data.get("step"),data.get("name"))
                tool_counts[group] += 1
                tools[key] = {"status":"running","call":tool_counts[group]}
            tool = tools[key]
            data["call"] = tool["call"]
            tool.update(data)
        elif kind=="skill":
            name = data.get("name","unknown")
            skills[name] = skills.get(name,0)+1
        if before is None or seq < before:
            timeline.append({"seq":seq,"at":row["at"],"attempt":row["attempt"],"kind":kind,**data})
    def meter(group):
        result = {k:sum(v[k] for v in group if k in v) if any(k in v for v in group) else None for k in (*METRICS,"estimate")}
        return dict(result,calls=len(group),reported=sum("total" in v for v in group),
                    failed=sum(v["status"]=="error" for v in group))
    groups = {}
    for call in calls.values():
        groups.setdefault((call["attempt"],call.get("name","unknown")),[]).append(call)
    tool_stats = {}
    for tool in tools.values():
        stat = tool_stats.setdefault(tool.get("name","unknown"),Counter())
        stat["calls"]+=1
        stat["running"]+=tool["status"]=="running"
        stat["failed"]+=tool["status"] in ("error","failed","blocked","cancelled","timeout")
        if "duration" in tool:
            stat["duration_ms"]+=tool["duration"]
    context = {k:max((row[k] for row in calls.values() if k in row),default=None)
               for k in ("messages","tools_offered","request_chars","input","estimate",*HOME_SIZES)}
    timeline = list(timeline)
    return {"status":snapshot.get("status"),"attempt":snapshot.get("attempt"),"cursor":snapshot.get("cursor"),"steps":steps,
            "events":events,"phases":phases,"before":timeline[-80]["seq"] if len(timeline)>80 else None,
            "context":context,"extensions":pins,"usage":meter(list(calls.values())),"skills":skills,"tools":tool_stats,
            "models":[{"attempt":a,"model":m,**meter(g)} for (a,m),g in groups.items()],
            "timeline":timeline[-80:],"observed":any(r["kind"]=="observer" for r in rows),
            "limited":any(r["kind"]=="limit" for r in rows)}
