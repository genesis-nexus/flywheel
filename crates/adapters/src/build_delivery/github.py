"""GitHub App installation transport for the trusted publisher, configured by the operator."""
import base64
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import build_opener, HTTPRedirectHandler, Request


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class GitHub:
    def __init__(self, repository, repository_id, bot_login, token, object_store, *,
                 api_url="https://api.github.com", git_url="https://github.com",
                 api_version="2022-11-28", token_file=None, publication_audience=None):
        self.repo, self.repo_id, self.bot = repository, repository_id, bot_login
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or any(
                part in (".", "..") for part in repository.split("/")):
            raise ValueError("Expected owner/repository")
        for endpoint in (api_url, git_url):
            parsed = urlsplit(endpoint)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or parsed.password is not None or parsed.query or parsed.fragment):
                raise ValueError("GitHub endpoints require credential-free HTTPS URLs")
        self.token, self.token_file, self.objects = token, token_file, object_store
        self.api_version = api_version
        self.url = api_url.rstrip("/") + "/repos/" + repository
        self.clone_url = git_url.rstrip("/") + "/" + repository + ".git"
        self.http = build_opener(NoRedirect())
        metadata = self.api("")
        if metadata["id"] != repository_id or metadata["clone_url"] != self.clone_url:
            raise ValueError("GitHub repository ID or clone URL mismatch")
        if publication_audience and publication_audience != metadata["visibility"] + "_repository":
            raise ValueError("GitHub repository visibility differs from the build profile")

    @classmethod
    def from_profile(cls, cfg, token, *, token_file=None, object_store=None):
        return cls(cfg["repository"], cfg["repository_id"], cfg["bot_login"], token, object_store,
                   api_url=cfg.get("github_api_url", "https://api.github.com"),
                   git_url=cfg.get("github_git_url", "https://github.com"),
                   api_version=cfg.get("github_api_version", "2022-11-28"),
                   token_file=token_file, publication_audience=cfg.get("publication_audience"))

    def installation_token(self):
        token = Path(self.token_file).read_text().strip() if self.token_file else self.token
        if not token:
            raise ValueError("Missing GitHub App installation token")
        return token

    def api(self, path, body=None):
        token = self.installation_token()
        request = Request(self.url + path, data=None if body is None else json.dumps(body).encode(),
                          headers={"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json",
                                   "Content-Type":"application/json","X-GitHub-Api-Version":self.api_version})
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
        git = ["git", "-C", self.objects, "-c", "core.hooksPath=/dev/null", "-c", "http.followRedirects=false"]
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        if self.token_file:
            # Limit the header to the verified clone URL. Keep its value out of argv and Git config files.
            creds = base64.b64encode(("x-access-token:" + self.installation_token()).encode()).decode()
            env["FLYWHEEL_GIT_AUTH_HEADER"] = "Authorization: Basic " + creds
            git.extend(["-c", "credential.helper=", "--config-env=http." + self.clone_url + ".extraHeader=FLYWHEEL_GIT_AUTH_HEADER"])
        result = subprocess.run(git + ["push", "--force-with-lease=" + ref + ":" + (prior or ""),
                                       self.clone_url, head + ":" + ref],
                                env=env, capture_output=True, timeout=45)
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
