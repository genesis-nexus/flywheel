"""Corporate admin and independent reviewer actions on the authenticated launcher."""
import json
import re
from pathlib import Path
from . import policy
from intake.store import db


class Organization:
    def __init__(self,path,profile,users=None):
        self.users=users
        self.path,self.profile=path,profile

    def route(self,path,method,data,user):
        actor=user["id"]
        if user["role"]=="viewer":
            if path=="/api/org/pending" and method=="GET":
                return []
            raise PermissionError("Organization review requires a reviewer or administrator")
        if path=="/api/org/pending" and method=="GET":
            return policy.pending(self.path,actor)
        match=re.fullmatch(r"/api/org/review/([a-f0-9-]{36})",path)
        if match and method in ("GET","POST"):
            return policy.endorsement(self.path,actor,match[1],data if method=="POST" else None)
        if user["role"]!="admin":
            raise PermissionError("Only an organization administrator can change policy or export audit events")
        if path=="/api/org/publications" and method=="GET":
            with db(self.path,write=False) as c:
                return [dict(row) for row in c.execute("SELECT * FROM organization_publish_retry ORDER BY terminal DESC,due LIMIT 100")]
        if path=="/api/org/profiles" and method=="GET":
            with db(self.path,write=False) as c:
                return {"active":policy.active(c)["version"],"versions":[dict(row) for row in
                        c.execute("SELECT id,created FROM organization_versions ORDER BY created DESC,id")]}
        if path in ("/api/org/activate","/api/org/rollback") and method=="POST":
            if not isinstance(data.get("expected"),str):
                raise ValueError("Refresh the active profile before changing it")
            if path.endswith("rollback"):
                with db(self.path,write=False) as c:
                    row=c.execute("SELECT document FROM organization_versions WHERE id=?",(data["version"],)).fetchone()
                if not row:
                    raise ValueError("Unknown organization profile version")
                document=json.loads(row[0])
            else:
                document=data["document"]
            if self.users is not None:
                from .bootstrap import validate_reviewers
                validate_reviewers(policy.resolve(document,self.profile["repository"]),self.users)
            return {"active":policy.activate(self.path,document,self.profile,actor,data["expected"])}
        if path=="/api/org/audit" and method=="POST":
            with db(self.path,write=False) as c:
                return policy.audit_page(c,int(data.get("after",0)))
        raise ValueError("Unknown organization operation")
