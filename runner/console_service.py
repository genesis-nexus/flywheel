"""Authenticated endpoints for the launcher's two consoles."""
import os
import http.client
import re
import shutil
import subprocess
import uuid
from . import sessions
from .publisher import Publisher, publisher_profile


class CodingConsole:
    def __init__(self, database, profile=None, publisher_config=None):
        self.path,self.profile,self.publisher,self.secret = database,profile,None,None
        sessions.initialize(database)
        if publisher_config:
            cfg=publisher_profile(publisher_config,profile)
            key=os.environ.get(cfg["webhook_secret_env"],"")
            if len(key)<24:
                raise ValueError("Configure a webhook signing secret of at least 24 characters")
            self.secret=key.encode()
            self.publisher=Publisher(database,profile,cfg)

    def setup(self):
        p=self.profile
        checks=[dict(label="Hermes coding profile",ready=bool(p),
                     detail=p["repository"] if p else "Start the launcher with --hermes-coding PROFILE.")]
        if p:
            engine = p.get("container_engine","docker")
            for label,cmd,hint in [
                ("Container engine",[engine,"info"],engine),
                ("Pinned Git commit",["git","-C",p["checkout"],"cat-file","-e",p["revision"]+"^{commit}"],p["revision"]),
                ("Hermes image",[engine,"image","inspect",p["hermes_image"]],p["hermes_image"]),
                ("Verifier image",[engine,"image","inspect",p["verifier_image"]],p["verifier_image"]),
                ("Model network",[engine,"network","inspect",p["network"]],p["network"])]:
                try:
                    ready=subprocess.run(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5).returncode==0
                except (OSError,subprocess.TimeoutExpired):
                    ready=False
                checks.append(dict(label=label,ready=ready,detail=hint))
            if "subscription" in p:
                from .subscriptions import PROVIDERS
                from .subscription_transport import check_connection
                sub = p["subscription"]
                try:
                    check_connection(sub["provider"], p["model"])
                    connected = True
                except (ValueError, OSError, http.client.HTTPException):
                    connected = False
                checks.append(dict(label=PROVIDERS[sub["provider"]], ready=connected,
                                   detail=f"Local worker for {sub['owner']} · {p['model']} · connect in VS Code"))
            else:
                checks.append(dict(label="Model configuration",ready=not p.get("key_env") or bool(os.getenv(p["key_env"])),
                               detail=f"{p['model']} · connectivity is checked on the first run"))
        checks.append(dict(label="GitHub App publisher",ready=bool(self.publisher and shutil.which("openssl")),
                           detail=("Draft PRs target "+self.publisher.cfg["base_branch"] if self.publisher else
                                   "Optional. Start the launcher with --github-publisher PROFILE to publish reviewed patches.")))
        return {"checks":checks}

    def route(self,method,path,body,user):
        if method=="GET" and path=="/api/coding/setup":
            if user["role"] not in ("editor","admin"):
                raise PermissionError("Only workflow authors can inspect setup")
            return self.setup()
        match=re.fullmatch(r"/api/coding/([a-f0-9-]{36})(?:/(followup|publish))?",path)
        if not match:
            raise ValueError("Unknown coding route")
        rid=str(uuid.UUID(match[1]))
        action=match[2]
        if method=="GET" and action is None:
            return sessions.view(self.path,rid,user,self.publisher is not None)
        if method=="POST" and action=="followup":
            return sessions.followup(self.path,rid,user,body["attempt"],body["text"])
        if method=="POST" and action=="publish" and self.publisher:
            return self.publisher.publish(rid,user,body["attempt"],body["digest"])
        raise ValueError("Coding action is unavailable")
