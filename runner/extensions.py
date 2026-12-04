"""Import immutable GitHub packages and bind each owner's selection at run admission."""
import base64
import hashlib
import json
import os
import re
from urllib.parse import quote, unquote, urlsplit

from intake.providers import fetch
from intake.store import db

SCHEMA = """
CREATE TABLE IF NOT EXISTS hermes_extensions (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, repo TEXT NOT NULL,
 revision TEXT NOT NULL, directory TEXT NOT NULL, entry TEXT NOT NULL, toolset TEXT NOT NULL,
 author TEXT NOT NULL, bundle TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS hermes_selection (
 owner TEXT NOT NULL, kind TEXT NOT NULL, name TEXT NOT NULL, extension TEXT NOT NULL,
 PRIMARY KEY(owner,kind,name));
CREATE TABLE IF NOT EXISTS hermes_run_extensions (
 run TEXT NOT NULL, extension TEXT NOT NULL, PRIMARY KEY(run,extension));
CREATE TRIGGER IF NOT EXISTS hermes_pin_extensions AFTER INSERT ON runs
 WHEN json_extract(NEW.snapshot,'$.template_id') IN ('hermes-pr-review','hermes-coding')
 BEGIN
 INSERT INTO hermes_run_extensions SELECT NEW.id,extension FROM hermes_selection WHERE owner=NEW.owner;
 END;
CREATE TABLE IF NOT EXISTS hermes_activity (
 run TEXT NOT NULL, attempt INTEGER NOT NULL, source TEXT NOT NULL, event TEXT NOT NULL,
 kind TEXT NOT NULL, at REAL NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(run,attempt,source,kind,event));
CREATE INDEX IF NOT EXISTS hermes_activity_at ON hermes_activity(at,run);
"""
SLUG = re.compile(r"[a-z][a-z0-9_-]{0,47}")
SHA = re.compile(r"[0-9a-f]{40}")
FIELDS = "e.id,e.kind,e.name,e.repo,e.revision,e.directory,e.entry,e.toolset,e.author"


def safe_path(value):
    if not isinstance(value, str) or len(value) > 240:
        raise ValueError("Invalid package path")
    for part in value.split("/"):
        if (not re.fullmatch(r"[A-Za-z0-9_. -]{1,100}", part) or part.endswith((".", " "))
                or part.casefold() in (".git", ".hg", ".svn")
                or re.fullmatch(r"(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", part, re.I)):
            raise ValueError("Unsupported package path")
    return value


def package(spec, get=fetch, *, admin=False):
    raw = str(spec.get("repo","")).strip().rstrip("/")
    linked_file = None
    directory = spec.get("directory","")
    ref = spec.get("ref") or "HEAD"
    if raw.startswith("https://"):
        link = urlsplit(raw)
        parts = link.path.strip("/").split("/")
        if link.netloc!="github.com" or len(parts)<2:
            raise ValueError("Use a github.com repository or package link")
        raw = "/".join(parts[:2])
        if len(parts)>2:
            if parts[2] not in ("tree","blob") or len(parts)<4:
                raise ValueError("Use a GitHub tree or file link")
            suffix = unquote("/".join(parts[3:]))
            ref = spec.get("ref") or unquote(parts[3])
            if suffix!=ref and not suffix.startswith(ref+"/"):
                raise ValueError("The selected ref must match the GitHub link")
            linked_dir = suffix[len(ref):].lstrip("/")
            if directory and directory!=linked_dir:
                raise ValueError("Use the directory from the GitHub link or enter a repository URL")
            directory = linked_dir
            if parts[2]=="blob":
                linked_file = linked_dir.rpartition("/")[2]
                directory = linked_dir.rpartition("/")[0]
    repo = raw.removesuffix(".git").lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}/[a-z0-9_][a-z0-9._-]{0,99}", repo):
        raise ValueError("Enter a GitHub repository as owner/repository or its HTTPS URL")
    if not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", ref) or ".." in ref or ref.startswith("/"):
        raise ValueError("Enter a Git branch, tag or full commit SHA")
    if directory:
        safe_path(directory)
    kind, name = spec.get("kind"), spec.get("name")
    if kind not in ("skill", "plugin", "mcp") or not isinstance(name,str) or not SLUG.fullmatch(name) or name=="flywheel-observer":
        raise ValueError("Choose a package type and a lowercase package name")
    safe_path(name)
    if linked_file and kind!="mcp" and linked_file not in (("SKILL.md",) if kind=="skill" else ("plugin.json","plugin.yaml","__init__.py")):
        raise ValueError("Link to the package directory or manifest")
    if kind == "skill" and (directory=="SKILL.md" or directory.endswith("/SKILL.md")):
        directory = directory.rpartition("/")[0]
    entry = safe_path(spec.get("entry") or linked_file or "") if kind=="mcp" else ""
    if entry and not entry.endswith((".py",".js",".mjs",".cjs")):
        raise ValueError("Select a Python or Node stdio server entry file")
    toolset = (spec.get("toolset") or "") if kind=="plugin" else ""
    if toolset and (not isinstance(toolset,str) or not SLUG.fullmatch(toolset)):
        raise ValueError("Invalid plugin toolset name")

    # This credential may publish only repositories explicitly shared with this workspace.
    headers = {"Accept":"application/vnd.github+json"}
    shared = {r.strip().lower() for r in os.getenv("FLYWHEEL_EXTENSION_GITHUB_REPOS","").split(",")}
    if admin and repo in shared and os.getenv("FLYWHEEL_EXTENSION_GITHUB_TOKEN"):
        headers["Authorization"] = "Bearer "+os.environ["FLYWHEEL_EXTENSION_GITHUB_TOKEN"]

    def obj(endpoint):
        return get("https://api.github.com/repos/"+repo+endpoint, headers)

    def sha(value):
        if not isinstance(value,str) or not SHA.fullmatch(value):
            raise ValueError("GitHub returned an invalid object ID")
        return value

    commit = obj("/commits/" + quote(ref,safe=""))
    revision = sha(commit["sha"])
    tree = sha(commit["commit"]["tree"]["sha"])
    for part in directory.split("/") if directory else ():
        result = obj("/git/trees/"+tree)
        match = next((n for n in result["tree"] if n["path"]==part and n["type"]=="tree"), None)
        if result.get("truncated") or not match:
            raise ValueError("Package directory was not found at this revision")
        tree = sha(match["sha"])
    listing = obj("/git/trees/"+tree+"?recursive=1")
    if listing.get("truncated") or len(listing["tree"])>160:
        raise ValueError("Choose a smaller package directory")
    files, paths, size = {}, set(), 0
    for node in listing["tree"]:
        path = safe_path(node["path"])
        if path.casefold() in paths:
            raise ValueError("Package contains ambiguous paths")
        paths.add(path.casefold())
        if node["type"] == "tree" and node["mode"]=="040000":
            continue
        if node["type"]!="blob" or node["mode"] not in ("100644","100755"):
            raise ValueError("Packages must contain ordinary files and directories")
        size += node["size"]
        if not 0<=node["size"]<=262144 or size>2*1024*1024 or len(files)>=80:
            raise ValueError("Package exceeds the file or size limit")
        files[path] = (sha(node["sha"]),node["size"],node["mode"])
    required = {"skill":["SKILL.md"], "plugin":["plugin.yaml","__init__.py"], "mcp":[entry]}[kind]
    if kind=="plugin" and "plugin.json" in files:
        required = ["plugin.json"]
    if not all(p in files for p in required):
        raise ValueError("Missing required package file: "+", ".join(required))
    bundle = {}
    for path, (oid,length,mode) in files.items():
        blob = obj("/git/blobs/"+oid)
        if blob.get("encoding")!="base64":
            raise ValueError("Invalid GitHub blob encoding")
        data = base64.b64decode("".join(blob["content"].split()),validate=True)
        if len(data)!=length or hashlib.sha1(b"blob "+str(len(data)).encode()+b"\0"+data).hexdigest()!=oid:
            raise ValueError("GitHub package content failed verification")
        bundle[path] = {"content":base64.b64encode(data).decode(),"executable":mode=="100755"}
    metadata = (kind,name,repo,revision,directory,entry,toolset)
    return (hashlib.sha256(json.dumps(metadata).encode()).hexdigest(), *metadata), bundle


def catalog(path, method, action, body, user, get=fetch):
    if method=="GET" and action=="":
        with db(path,write=False) as c:
            return [dict(row) for row in c.execute(f"""SELECT {FIELDS},s.extension IS NOT NULL AS enabled
                FROM hermes_extensions e LEFT JOIN hermes_selection s ON s.extension=e.id AND s.owner=?
                ORDER BY e.name,e.rowid DESC""",(user["id"],))]
    if method!="POST" or user["role"] not in ("admin","editor"):
        raise PermissionError("An editor or administrator can configure extensions")
    if action=="import":
        if body.get("kind") in ("plugin","mcp") and user["role"]!="admin":
            raise PermissionError("An administrator must import executable packages")
        meta, bundle = package(body,get,admin=user["role"]=="admin")
        with db(path) as c:
            c.execute("INSERT OR IGNORE INTO hermes_extensions VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (*meta,user["id"],json.dumps(bundle)))
        return {"id":meta[0]}
    if action=="select" and type(body.get("enabled")) is bool:
        with db(path) as c:
            row = c.execute("SELECT * FROM hermes_extensions WHERE id=?",(body.get("id"),)).fetchone()
            if not row:
                raise ValueError("Unknown extension revision")
            if body["enabled"]:
                if not c.execute("SELECT 1 FROM hermes_selection WHERE owner=? AND kind=? AND name=?",
                                 (user["id"],row["kind"],row["name"])).fetchone() and c.execute(
                        "SELECT count(*) FROM hermes_selection WHERE owner=?",(user["id"],)).fetchone()[0]>=16:
                    raise ValueError("Choose up to 16 extensions per worker run")
                c.execute("INSERT OR REPLACE INTO hermes_selection VALUES(?,?,?,?)",
                          (user["id"],row["kind"],row["name"],row["id"]))
            else:
                c.execute("DELETE FROM hermes_selection WHERE owner=? AND extension=?",(user["id"],row["id"]))
        return {"ok":True}
    raise ValueError("Unknown extension command")
