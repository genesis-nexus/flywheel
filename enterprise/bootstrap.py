import json
import secrets
from pathlib import Path
from . import policy
from .identity import Identity
from .console import Organization
from intake.store import SCHEMA,db


def principals(definitions,credentials):
    result=[]
    ids=set()
    for entry in definitions:
        name=entry["id"]
        if name in ids or not name or not isinstance(name,str) or entry["role"] not in ("admin","editor","reviewer","viewer"):
            raise ValueError("Choose unique corporate principal IDs and supported roles")
        if set(entry)-{"id","role","budget_cents","read_owners"}:
            raise ValueError("Unknown corporate principal option")
        ids.add(name)
        result.append(dict(entry,token=credentials.setdefault("corporate/"+name,secrets.token_urlsafe(36))))
    if not any(u["role"]=="admin" for u in result):
        raise ValueError("Configure an organization administrator")
    return result


def configure(database,profile,users,config,base):
    from runner.sessions import initialize
    with db(database) as c:
        c.executescript((Path(__file__).resolve().parents[1]/"db/schema.sql").read_text())
        c.executescript(SCHEMA)
    initialize(database)
    policy.initialize(database)
    profile_doc=json.loads((base/config["policy"]).read_text())
    with db(database,write=False) as c:
        current=policy.active(c)
        if current:
            existing=json.loads(c.execute("SELECT document FROM organization_versions WHERE id=?",(current["version"],)).fetchone()[0])
            if existing["organization"]!=profile_doc["organization"] or current["repository"]!=profile["repository"]:
                raise ValueError("This workspace belongs to a different organization or repository")
            policy.check_worker(json.loads(current["effective"]),profile)
        elif c.execute("SELECT 1 FROM runs LIMIT 1").fetchone():
            raise ValueError("Initialize a dedicated corporate workspace before admitting runs")
    identity=Identity(base/config["identity"],users)
    selected=json.loads(current["effective"]) if current else policy.resolve(profile_doc,profile["repository"])
    validate_reviewers(selected,users)
    bot=config.get("auto_reviewer")
    if bot:
        if bot in identity.subjects.values() or not any(u["id"]==bot and u["role"]=="reviewer" for u in users):
            raise ValueError("Automatic publication requires a dedicated non-interactive reviewer")
        with db(database) as c:
            prior=c.execute("SELECT principal FROM organization_automation").fetchone()
            if prior and prior[0]!=bot:
                raise ValueError("Restore the original service reviewer or use a new workspace")
            c.execute("INSERT OR IGNORE INTO organization_automation VALUES(1,?)",(bot,))
    else:
        with db(database) as c:
            if c.execute("SELECT 1 FROM organization_automation").fetchone():
                raise ValueError("Restore this workspace's configured service reviewer")
    if not current:
        policy.activate(database,profile_doc,profile,"bootstrap",expected="")
    return identity,Organization(database,profile,users)


def validate_connections(profiles,users,reserved):
    """Check operator-defined read contracts before passing any credential to a connector."""
    import re
    from urllib.parse import urlsplit
    names={u["id"] for u in users}
    used=set(reserved)
    for profile in profiles.values():
        kind=profile.get("provider")
        if kind not in ("github","jira","qmetry"):
            raise ValueError("Unsupported connector contract")
        token=profile.get("token_env","")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*",token) or token in used:
            raise ValueError("Give each connector its own credential environment variable")
        used.add(token)
        owners=set(profile.get("owners",[])); audience=set(profile.get("audience",[]))
        if not owners or not owners<=audience<=names:
            raise ValueError("Connection owners and audience must be configured principals")
        if kind=="github" and (not profile.get("resources") or not all(isinstance(v,str) and v for v in profile["resources"])):
            raise ValueError("Declare allowed GitHub resources")
        if kind in ("jira","qmetry"):
            url=urlsplit(profile.get("site",""))
            if url.scheme!="https" or not url.hostname or url.username or url.password or url.query or url.fragment:
                raise ValueError("Configure an HTTPS connector site")
            if not profile.get("projects" if kind=="jira" else "collections"):
                raise ValueError("Declare allowed Jira projects or QMetry collections")


def validate_reviewers(selected,users):
    eligible={u["id"] for u in users if u["role"] in ("editor","reviewer","admin")}
    if not set(selected["reviewers"]) <= eligible:
        raise ValueError("Policy reviewers must be enabled review principals")
