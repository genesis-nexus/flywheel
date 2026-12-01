"""GitHub App installation transport for the trusted publisher, configured by the operator."""
import json
import os
import subprocess
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import build_opener, HTTPRedirectHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class GitHub:
    def __init__(self, repository, repository_id, bot_login, token, object_store):
        self.repo, self.repo_id, self.bot = repository, repository_id, bot_login
        self.token, self.objects = token, object_store
        self.url = "https://api.github.com/repos/" + "/".join(quote(x, safe="") for x in repository.split("/"))
        self.http = build_opener(NoRedirect())
        if self.api("")["id"] != repository_id:
            raise ValueError("Repository ID mismatch")

    def api(self, path, body=None):
        request = Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                          headers={"Authorization":"Bearer "+self.token,"Accept":"application/vnd.github+json",
                                   "Content-Type":"application/json","X-GitHub-Api-Version":"2022-11-28"})
        with self.http.open(request,timeout=15) as response:
            raw = response.read(4_000_001)
        if len(raw)>4_000_000:
            raise RuntimeError("Provider response exceeds limit")
        return json.loads(raw)

    def scope(self, repo):
        if repo != self.repo:
            raise ValueError("Repository denied")

    def observe_branch(self, repo, ref):
        self.scope(repo)
        try:
            result = self.api("/git/ref/" + quote(ref.removeprefix("refs/"), safe="/"))
        except HTTPError as exc:
            if exc.code == 404:
                return None
            raise
        if result["ref"] != ref or result["object"]["type"] != "commit":
            raise RuntimeError("Unexpected reference")
        return result["object"]["sha"]

    def push(self, repo, ref, prior, head):
        self.scope(repo)
        # The operator provisions the scoped Git credential helper in the trusted bare
        # object store. Use a fixed URL and disable hooks and HTTP redirects.
        result = subprocess.run(["git","-C",self.objects,"-c","core.hooksPath=/dev/null","-c","http.followRedirects=false",
            "push","--force-with-lease="+ref+":"+(prior or ""), "https://github.com/"+repo+".git",head+":"+ref],
            env=dict(os.environ,GIT_TERMINAL_PROMPT="0"),capture_output=True,timeout=45)
        if result.returncode:
            raise RuntimeError("Push requires reconciliation")

    @staticmethod
    def marker(op):
        return "<!-- flywheel-operation " + op + " -->"

    def lookup_pr(self, repo, op, base_ref, base, head_ref, head):
        self.scope(repo)
        branch = head_ref.removeprefix("refs/heads/")
        query = urlencode(dict(state="all", head=repo.split("/")[0]+":"+branch, per_page=2))
        pulls = self.api("/pulls?"+query)
        if not pulls:
            return None
        if len(pulls) != 1:
            return {"status":"conflict"}
        pr = pulls[0]
        if not (pr["state"]=="open" and pr["draft"] and pr["user"]["login"]==self.bot and
                self.marker(op) in (pr["body"] or "").splitlines() and
                all((pr[k].get("repo") or {}).get("id")==self.repo_id for k in ("base","head"))):
            return {"status":"conflict"}
        return dict(status="confirmed", draft=True, operation=op, repository=repo, number=pr["number"],
                    base_ref="refs/heads/"+pr["base"]["ref"], base_sha=pr["base"]["sha"],
                    head_ref="refs/heads/"+pr["head"]["ref"], head_sha=pr["head"]["sha"])

    def create_draft(self, repo, op, base_ref, base, head_ref, head):
        self.scope(repo)
        self.api("/pulls",dict(base=base_ref.removeprefix("refs/heads/"),head=head_ref.removeprefix("refs/heads/"),
                              title="Repository build "+op,body=self.marker(op),draft=True))
