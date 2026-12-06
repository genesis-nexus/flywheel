"""Hermes plugin loaded only in the disposable agent container."""
import hashlib
import json
import os
from pathlib import Path
import stat
import re
import uuid


def label(value):
    return value if isinstance(value,str) and re.fullmatch(r"[A-Za-z0-9_./:@+-]{1,128}",value) else None


def emit(kind, identity=None, **payload):
    key = hashlib.sha256(str(identity).encode()).hexdigest() if identity else uuid.uuid4().hex
    data = {"kind":kind,"id":key,**{k:v for k,v in payload.items() if v is not None}}
    frame = b"FW_EVENT "+json.dumps(data, separators=(",",":")).encode()+b"\n"
    # The detached Hermes gateway redirects its own stderr to a log. The
    # container entrypoint still has the bounded worker telemetry stream.
    if os.environ.get("FLYWHEEL_CONTAINER_OBSERVER") == "1":
        try:
            with open("/proc/1/fd/2", "ab", buffering=0) as stream:
                stream.write(frame)
            return
        except OSError:
            pass
    os.write(2, frame)


def number(*values):
    return next((v for v in values if type(v) is int and 0<=v<10**12),None)


def home_sizes():
    home = os.getenv("HERMES_HOME")
    if not home:
        return {}
    sizes = {}
    for key,relative in (("session_db_bytes","state.db"),("session_wal_bytes","state.db-wal"),
                         ("memory_note_bytes","memories/MEMORY.md"),("user_note_bytes","memories/USER.md")):
        try:
            info = (Path(home)/relative).lstat()
            if stat.S_ISREG(info.st_mode):
                sizes[key] = info.st_size
        except OSError:
            continue
    return sizes


def model_start(api_request_id=None,model=None,approx_input_tokens=None,**kw):
    emit("request",api_request_id,name=label(model),estimate=number(approx_input_tokens),
         messages=number(kw.get("message_count")),tools_offered=number(kw.get("tool_count")),
         request_chars=number(kw.get("request_char_count")),**home_sizes())


def model_end(api_request_id=None,model=None,response_model=None,usage=None,error=None,**kw):
    u = usage if isinstance(usage,dict) else {}
    # Neither Copilot bridge forwards a usage receipt. Hermes can synthesize zeroes.
    if os.getenv("FLYWHEEL_MODEL_SOURCE") in ("copilot", "copilot-cli"):
        u = {}
    i = number(u.get("prompt_tokens"),u.get("input_tokens"))
    o = number(u.get("completion_tokens"),u.get("output_tokens"))
    total = number(u.get("total_tokens"), i+o if i is not None and o is not None else None)
    cached = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
    detail = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
    emit("response",api_request_id,name=label(response_model) or label(model),status="error" if error else "ok",
         input=i,output=o,total=total,cached=number(u.get("cache_read_tokens"),cached.get("cached_tokens")),
         cache_write=number(u.get("cache_write_tokens"),u.get("cache_creation_input_tokens")),
         reasoning=number(u.get("reasoning_tokens"),detail.get("reasoning_tokens")))


def tool_start(tool_name=None,tool_call_id=None,**kw):
    emit("tool_start",tool_call_id,name=label(tool_name))


def tool_end(tool_name=None,tool_call_id=None,status=None,args=None,duration_ms=None,**kw):
    status = status if status in ("ok","success","error","blocked","failed","cancelled","timeout") else "unknown"
    emit("tool_end",tool_call_id,name=label(tool_name),status=status,
         duration=number(int(duration_ms)) if type(duration_ms) in (int,float) and 0<=duration_ms<10**12 else None)


def skill_loaded(action=None,skill_name=None,session_id=None,use_count=None,**kw):
    if action=="loaded" and label(skill_name):
        key = (session_id,skill_name,use_count) if use_count is not None else None
        emit("skill",key,name=skill_name)


def register(ctx):
    hooks = {"pre_tool_call":tool_start,"post_tool_call":tool_end,"pre_api_request":model_start,
             "post_api_request":model_end,"api_request_error":lambda **kw:model_end(**{**kw,"error":True}),
             "on_skill_lifecycle":skill_loaded,"pre_auxiliary_call":model_start,"post_auxiliary_call":model_end}
    for name, callback in hooks.items():
        ctx.register_hook(name,callback)
    emit("observer","ready")
