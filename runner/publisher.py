"""Publish an approved patch through the configured GitHub connection."""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
import unicodedata
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener
import uuid

from intake.store import db, issue_for_run
from .sessions import Conflict, evidence_id, visible


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class RemoteError(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__(f"GitHub returned HTTP {status}")


class GitHub:
    def __init__(self, profile):
        self.profile = profile
        self.opener = build_opener(NoRedirect)
        self.token = None
        self.last_request = ""

    def request(self, method, path, body=None, token=None):
        payload = json.dumps(body).encode() if body is not None else None
        self.last_request = method + " https://api.github.com" + path
        req = Request("https://api.github.com"+path, data=payload, method=method, headers={
            "Authorization":"Bearer "+(token or self.token), "Accept":"application/vnd.github+json",
            "Content-Type":"application/json","User-Agent":"Flywheel-Draft-Publisher"})
        try:
            with self.opener.open(req, timeout=25) as res:
                return json.load(res)
        except HTTPError as exc:
            raise RemoteError(exc.code) from exc

    def app_token(self):
        def enc(value):
            return base64.urlsafe_b64encode(value).rstrip(b"=")
        now = int(time.time())
        header = enc(b'{"alg":"RS256","typ":"JWT"}')
        claims = enc(json.dumps(dict(iss=str(self.profile["app_id"]),iat=now-60,exp=now+480)).encode())
        payload = header+b"."+claims
        def sign(path):
            return subprocess.run(["openssl","dgst","-sha256","-sign",str(path)],
                                  input=payload,capture_output=True,check=True,timeout=10).stdout
        if "private_key_pem" in self.profile:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "app.pem"
                path.write_text(self.profile["private_key_pem"], encoding="ascii")
                sig = sign(path)
        else:
            sig = sign(self.profile["private_key"])
        return (payload+b"."+enc(sig)).decode()

    def authenticate(self):
        if self.profile.get("auth_method") == "pat":
            self.token = self.profile["pat"]
            return
        jwt = self.app_token()
        data = self.request("POST",f"/app/installations/{self.profile['installation_id']}/access_tokens",
                            {"repositories":[self.profile["repository"].split("/")[1]],
                             "permissions":{"contents":"write","pull_requests":"write"}},token=jwt)
        self.token = data["token"]


def personal_token(value):
    if not isinstance(value, str) or not re.fullmatch(r"[!-~]{1,4096}", value):
        raise ValueError("Enter a valid GitHub personal access token")
    return value


def publisher_profile(path, coding):
    path = Path(path).resolve()
    cfg = json.loads(path.read_text())
    method = cfg.get("auth_method", "app")
    if method == "pat":
        token_file = cfg.get("token_file")
        if not isinstance(token_file, str) or not token_file:
            raise ValueError("Specify the file containing the publisher token in token_file")
        cfg["pat"] = personal_token((path.parent/token_file).read_text(encoding="utf-8").strip())
    elif method == "app":
        if not all(str(cfg.get(k,"")).isdigit() for k in ("app_id","installation_id")):
            raise ValueError("Supply GitHub App and installation IDs")
        cfg["private_key"] = str((path.parent/cfg["private_key"]).resolve(strict=True))
    else:
        raise ValueError("Choose GitHub App or personal access token authentication")
    cfg["repository"] = coding["repository"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*",cfg["base_branch"]):
        raise ValueError("Invalid publication base branch")
    subprocess.run(["git","check-ref-format","refs/heads/"+cfg["base_branch"]],check=True)
    branch = cfg["base_branch"]
    revision = coding.get("revision")
    try:
        tip = pinned_tip(coding, branch)
    except (OSError, ValueError, subprocess.SubprocessError):
        tip = ""
    if not tip:
        logging.getLogger(__name__).warning(
            "Publisher preflight skipped: could not resolve refs/remotes/origin/%s in the coding checkout", branch)
    elif revision != tip:
        # A pin that lags the base branch is normal between a merge and the next deploy, so this
        # warns at load and refuses only when a publication is attempted.
        cfg["revision_lag"] = dict(revision=revision, tip=tip, base_branch=branch)
        logging.getLogger(__name__).warning(
            "Pinned revision %s is behind the tip of %s (%s). Publication will be refused until the coding profile is re-pinned.",
            revision, branch, tip)
    return cfg


def pinned_tip(coding, branch):
    """Return the checkout's recorded tip for branch, or raise when it cannot be read."""
    if not coding.get("revision") or not coding.get("checkout"):
        raise ValueError("coding profile has no revision or checkout")
    return subprocess.run(["git", "rev-parse", "--verify", "--quiet", "refs/remotes/origin/" + branch],
                          cwd=coding["checkout"], capture_output=True, text=True,
                          check=True, timeout=5).stdout.strip()


def check_pin(coding, cfg):
    """Refuse publication when the pinned revision is no longer the tip of the base branch."""
    failed = cfg.get("pin_move_failed")
    if failed and coding.get("revision") != failed["tip"]:
        raise Conflict(f"Pinned revision {coding.get('revision')} is not the tip of {failed['base_branch']} "
                       f"({failed['tip']}). Re-pin the coding profile and run and review a fresh candidate.")
    try:
        tip = pinned_tip(coding, cfg["base_branch"])
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    revision = coding.get("revision")
    if tip and revision and revision != tip:
        raise Conflict(f"Pinned revision {revision} is not the tip of {cfg['base_branch']} ({tip}). "
                       "Re-pin the coding profile and run and review a fresh candidate.")


def app_credentials(body, saved):
    app_id = body.get("app_id")
    if not isinstance(app_id, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", app_id):
        raise ValueError("Enter the numeric App ID from the GitHub App settings")
    same_app = saved.get("app_id") == app_id
    pem = body.get("private_key_pem") or (saved.get("private_key_pem") if same_app else None)
    if (not isinstance(pem, str) or len(pem) > 16384 or
            not re.fullmatch(r"-----BEGIN (RSA PRIVATE KEY|PRIVATE KEY)-----[a-zA-Z0-9+/=\r\n]+-----END \1-----\s*", pem)):
        raise ValueError("Choose the private key (.pem) downloaded from this GitHub App")
    return {"app_id":app_id, "private_key_pem":pem}, same_app


def discover_publisher(repository, body, saved):
    """Verify GitHub access before replacing the staged publisher configuration."""
    method = body.get("auth_method", "app")
    if method == "pat":
        same = saved.get("auth_method") == "pat" and saved.get("repository") == repository
        cfg = {"auth_method":"pat", "pat":personal_token(body.get("pat") or (saved.get("pat") if same else None))}
    elif method == "app":
        cfg, same = app_credentials(body, saved)
    else:
        raise ValueError("Choose GitHub App or personal access token authentication")
    secret = body.get("webhook_secret") or (saved.get("webhook_secret", "") if same else "")
    if body.get("webhooks") is not True:
        secret = ""
    elif not isinstance(secret, str) or not 24 <= len(secret) <= 4096:
        raise ValueError("Use the same webhook secret as GitHub, at least 24 characters long")
    branch = body.get("branch_override", "")
    if not isinstance(branch, str) or len(branch) > 255:
        raise ValueError("Enter a valid target branch")
    cfg.update(repository=repository, webhook_secret=secret, branch_override=branch)
    api = GitHub(cfg)
    repo = "/repos/" + repository
    try:
        if method == "app":
            installation = api.request("GET", repo+"/installation", token=api.app_token())
            cfg["installation_id"] = installation["id"]
            if installation.get("suspended_at") or any(installation["permissions"].get(key) != "write"
                                                       for key in ("contents", "pull_requests")):
                raise ValueError("Enable the installation and grant Contents and Pull requests read and write access")
        api.authenticate()
        if method == "pat":
            repo_info = api.request("GET", repo)
            if repo_info.get("permissions", {}).get("push") is False:
                raise ValueError("The token owner needs write access to the worker repository")
            api.request("GET", repo+"/pulls?per_page=1")
            cfg["base_branch"] = branch or repo_info["default_branch"]
        else:
            cfg["base_branch"] = branch or api.request("GET", repo)["default_branch"]
        if branch:
            try:
                api.request("GET", repo+"/branches/"+quote(branch, safe=""))
            except RemoteError as error:
                if error.status == 404:
                    raise ValueError("The target branch was not found in the worker repository") from None
                raise
    except RemoteError as error:
        if method == "pat":
            if error.status == 401:
                raise ValueError("GitHub rejected the token. Replace it if it expired or was revoked") from None
            raise ValueError(f"GitHub returned HTTP {error.status}. Check the token’s repository access, permissions and organization approval") from None
        if error.status == 401:
            raise ValueError("GitHub rejected the App credentials. Check the App ID and private key") from None
        if error.status == 404:
            raise ValueError("Install the GitHub App on the worker repository and try again") from None
        raise ValueError(f"GitHub returned HTTP {error.status}. Check the installation access and try again") from None
    except FileNotFoundError:
        raise ValueError("Install OpenSSL on the computer running Flywheel") from None
    except subprocess.SubprocessError:
        raise ValueError("OpenSSL could not sign with this key. Choose the private key for this GitHub App") from None
    except (OSError, KeyError) as error:
        # The status code is not the problem here: the request never completed, or the reply was
        # not the object expected. Name both the failure and the call that hit it, otherwise this
        # reads as "check your network" when it may be a TLS interception or a proxy.
        raise ValueError(f"Could not verify the publishing connection with GitHub: "
                         f"{type(error).__name__}: {error}"
                         + (f" (while asking {api.last_request})" if api.last_request else "")
                         + ". Check connectivity and any HTTPS proxy. If this machine inspects TLS, "
                           "trust its root certificate with --ca-bundle PATH (or set "
                           "FLYWHEEL_CA_BUNDLE), then run this command again") from None
    return cfg


def candidate_objects(checkout, candidate):
    patch = candidate["patch"].encode()
    if hashlib.sha256(patch).hexdigest() != candidate["digest"] or len(patch)>24000:
        raise Conflict("Verified patch digest mismatch")
    base = candidate["base"]
    if not re.fullmatch(r"[0-9a-f]{40}",base):
        raise Conflict("Invalid base revision")
    with tempfile.TemporaryDirectory() as tmp:
        env = {"PATH":os.environ["PATH"], "HOME":tmp,"GIT_CONFIG_NOSYSTEM":"1",
               "GIT_CONFIG_GLOBAL":os.devnull,"GIT_TERMINAL_PROMPT":"0"}
        if os.name == "nt":
            env["SystemRoot"] = os.environ["SystemRoot"]
        def git(directory,*args,data=None):
            return subprocess.run(["git","-C",directory,*args],input=data,env=env,check=True,
                                  capture_output=True,timeout=45).stdout
        original = git(checkout,"rev-parse","--verify",base+"^{tree}").decode().strip()
        git(tmp,"init","--bare","--template=","-q")
        # Import the base tree from the operator checkout without applying untrusted code
        # to its working tree or loading repository-supplied hooks in the publisher.
        with tempfile.TemporaryFile() as pack:
            subprocess.run(["git","-C",checkout,"pack-objects","--revs","--stdout"],
                           input=(original+"\n").encode(),env=env,check=True,stdout=pack,timeout=60)
            pack.seek(0)
            subprocess.run(["git","-C",tmp,"index-pack","--stdin"],stdin=pack,env=env,
                           capture_output=True,timeout=60,check=True)
        git(tmp,"read-tree",original)
        git(tmp,"apply","--cached","--binary","--whitespace=nowarn","-",data=patch)
        target = git(tmp,"write-tree").decode().strip()
        raw = git(tmp,"diff","--cached","--no-renames","--no-abbrev","--raw","-z",original,"--").split(b"\x00")
        changes = []
        # Summarize the verified tree without copying patch text or filenames into the PR body.
        summary = dict(added=0, modified=0, deleted=0)
        for header, name in zip(raw[0:-1:2],raw[1::2]):
            oldmode, mode, old, oid, status = header.decode().split()
            name = name.decode()
            summary[{"A": "added", "D": "deleted"}.get(status, "modified")] += 1
            if status=="D":
                changes.append((name,oldmode[1:],None,None))
            else:
                if mode not in ("100644","100755","120000") or int(git(tmp,"cat-file","-s",oid))>5*1024*1024:
                    raise Conflict("Unsupported object in the approved change")
                changes.append((name,mode,oid,git(tmp,"cat-file","blob",oid)))
        if not changes:
            raise Conflict("Approved patch contains no changes")
        return original, target, changes, summary


USAGE_FIELDS = (("input", "Input tokens"), ("output", "Output tokens"),
                ("total", "Total tokens"), ("cached", "Cached tokens"),
                ("cache_write", "Cache-write tokens"), ("reasoning", "Reasoning tokens"))


def reported_usage(conn, rid, attempt):
    # Telemetry is optional, and usage from a rejected attempt must not be counted.
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hermes_activity'").fetchone():
        return {}
    totals = {}
    for row in conn.execute("SELECT payload FROM hermes_activity WHERE run=? AND attempt=? AND kind='response'",
                            (rid, attempt)):
        try:
            report = json.loads(row[0])
        except (TypeError, ValueError):
            continue
        if not isinstance(report, dict):
            continue
        for key, _ in USAGE_FIELDS:
            count = report.get(key)
            if type(count) is int and count >= 0:
                totals[key] = totals.get(key, 0) + count
    return totals


def public_name(value):
    # Only accept identifier-shaped names, not URLs, command lines, or arbitrary text.
    if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:+-]{0,127}", value) and "://" not in value:
        if not re.search(r"(?:^|[/.:])(?:gh[pousr]_|github_pat_|sk-|xox[baprs]-)", value, re.IGNORECASE):
            return value
    return "not recorded"


def draft_pr_body(record):
    """Render only public facts; never interpolate the patch, logs, or raw record."""
    sections = []
    if record.get("issue") is not None:
        sections.append(f"Refs #{record['issue']}")
    summary = record["patch_summary"]
    sections.append(f"## What changed\n\nFiles added: {summary['added']}; modified: {summary['modified']}; "
                    f"deleted: {summary['deleted']}.")
    tests = str(record["tests_passed"]).lower()
    if record.get("verification") == "patch":
        tests = "not run"  # only Git looked at the patch, so a pass here says nothing about the tests
        check = "Independent patch check (Git whitespace and conflict markers)"
    elif record.get("check_name"):
        check = f"Independent project verifier: {public_name(record['check_name'])}"
    else:
        check = "Independent project verifier"
    sections.extend([
        f"## Verification\n\n- `tests_passed`: `{tests}`\n- Check: {check}",
        f"## Run details\n\n- Run id: `{record['id']}`\n- Verified patch SHA-256: `{record['digest']}`\n"
        f"- Harness: Hermes\n- Model: {public_name(record.get('model'))}",
    ])
    wall = record.get("wall_seconds")
    if type(wall) in (int, float) and 0 <= wall < math.inf:
        sections[-1] += f"\n- Wall seconds: {wall}"
    usage = record.get("usage", {})
    for key, label in USAGE_FIELDS:
        count = usage.get(key)
        if type(count) is int and count >= 0:
            sections[-1] += f"\n- {label}: {count}"
    return "\n\n".join(sections)


def branch_slug(title):
    """Lowercase ASCII words joined by single hyphens, at most 40 characters."""
    text = unicodedata.normalize("NFKD", str(title or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:40].rstrip("-")


def issue_title(c, rid):
    # The admitted snapshot is fixed for the run, so later issue edits do not move its branch.
    row = c.execute("SELECT json_extract(snapshot,'$.title') FROM intake_dispatch WHERE run=? AND template='hermes-coding'",
                    (rid,)).fetchone()
    return row[0] if row else None


def publication_branch(rid, digest, issue=None, title=None):
    if issue is None:
        return "flywheel/"+str(uuid.UUID(rid))+"-"+digest[:12]
    slug = branch_slug(title)
    return f"flywheel/{int(issue)}-{slug}" if slug else f"flywheel/{int(issue)}"


def publication_branches(rid, digest, issue=None, title=None):
    """Every head name this run can have published under: the current one, then the pre-#75 run-and-digest shape."""
    current = publication_branch(rid, digest, issue, title)
    legacy = "flywheel/"+str(uuid.UUID(rid))+"-"+digest[:12]
    return (current,) if current == legacy else (current, legacy)


def open_draft(api, cfg, checkout, candidate, rid, created, record):
    repo = cfg["repository"]
    root = "/repos/"+repo
    branch = publication_branch(rid, candidate["digest"], record.get("issue"), record.get("issue_title"))
    base_branch, base = cfg["base_branch"],candidate["base"]
    def get(path):
        return api.request("GET",root+path)
    def post(path,body):
        return api.request("POST",root+path,body)
    original, target, changes, summary = candidate_objects(checkout,candidate)
    if get("/git/commits/"+base)["tree"]["sha"] != original:
        raise Conflict("Local and GitHub base trees disagree")
    headpath = "/git/ref/heads/"+branch
    try:
        head = get(headpath)["object"]["sha"]
    except RemoteError as e:
        if e.status!=404:
            raise
        head = None
    def existing_pr(expected=None):
        # This deterministic branch is owned by one run. Include closed drafts on retry.
        prs = get("/pulls?"+urlencode(dict(state="all",head=repo.split("/")[0]+":"+branch,base=base_branch)))
        for pr in prs:
            if pr["head"]["ref"]==branch and pr["base"]["ref"]==base_branch:
                if not pr["head"].get("repo"):
                    raise Conflict("The recorded PR head repository is unavailable")
                if pr["head"]["repo"]["full_name"].lower()!=repo.lower():
                    continue
                if expected and pr["head"]["sha"] != expected:
                    raise Conflict("The PR head differs from the reviewed candidate")
                return pr
        return None
    def check_base():
        if get("/git/ref/heads/"+quote(base_branch,safe="/"))["object"]["sha"] != base:
            raise Conflict("The target branch moved. Run and review a fresh candidate.")
    prior = existing_pr(head)
    if prior or head:
        head = head or prior["head"]["sha"]
        remote = get("/git/commits/"+head)
        if remote["tree"]["sha"]!=target or [p["sha"] for p in remote["parents"]]!=[base]:
            raise Conflict("Publication branch already contains a different change")
        if prior:
            return prior["number"],head
    else:
        check_base()
        entries = []
        for name,mode,oid,blob in changes:
            if blob is not None:
                uploaded = post("/git/blobs",{"encoding":"base64","content":base64.b64encode(blob).decode()})
                if uploaded["sha"]!=oid:
                    raise Conflict("Uploaded blob digest mismatch")
            entries.append(dict(path=name,mode=mode,type="blob",sha=oid))
        built = post("/git/trees",{"base_tree":original,"tree":entries})
        if built["sha"]!=target:
            raise Conflict("GitHub did not reconstruct the verified tree")
        # GitHub noreply addresses belong to specific accounts.
        identity = dict(name="Flywheel automation",email="publisher@flywheel.invalid",
                        date=datetime.fromtimestamp(created,timezone.utc).isoformat())
        head = post("/git/commits",dict(message="Flywheel reviewed change "+rid,tree=target,parents=[base],
                                        author=identity,committer=identity))["sha"]
        try:
            post("/git/refs",{"ref":"refs/heads/"+branch,"sha":head})
        except RemoteError as e:
            if e.status not in (409,422) or get(headpath)["object"]["sha"]!=head:
                raise
    check_base()
    try:
        issue = record["issue"]
        title = f"Implement issue #{issue}" if issue else "Flywheel reviewed change "+rid[:8]
        description = draft_pr_body(dict(record, patch_summary=summary))
        pr = post("/pulls",dict(title=title,head=branch,base=base_branch,draft=True,body=description))
    except RemoteError as e:
        if e.status!=422:
            raise
        pr = existing_pr(head)
        if not pr:
            raise
    if pr["head"]["sha"]!=head or pr["head"]["ref"]!=branch:
        raise Conflict("Published head differs from the reviewed candidate")
    return pr["number"],head


class Publisher:
    def __init__(self,path,coding,cfg,api_factory=GitHub,profile_file=None):
        self.path,self.coding,self.cfg,self.api_factory = path,coding,cfg,api_factory
        self.profile_file = profile_file

    def publish(self, rid, user, attempt, digest):
        check_pin(self.coding, self.cfg)
        with db(self.path) as c:
            run = visible(c,rid,user)
            approval = c.execute("SELECT * FROM coding_signoffs WHERE run=?",(rid,)).fetchone()
            if not approval or approval["reviewer"]!=user["id"]:
                raise PermissionError("The assigned reviewer must approve and publish this patch")
            if run["status"]!="completed" or run["attempt"]!=attempt or approval["attempt"]!=attempt:
                raise Conflict("The approved attempt changed")
            row = c.execute("SELECT candidate,body_hash FROM coding_attempts WHERE run=? AND attempt=?",(rid,attempt)).fetchone()
            if not row or not row["candidate"]:
                raise Conflict("No verified publication record for this attempt")
            candidate = json.loads(row["candidate"])
            if approval["ordinal"] >= len(run["artifacts"]):
                raise Conflict("Approved evidence is unavailable")
            evidence = run["artifacts"][approval["ordinal"]]
            artifact = evidence["artifact"]
            if (not approval["evidence_id"] or evidence_id(candidate)!=approval["evidence_id"]
                    or artifact.get("verification_id")!=approval["evidence_id"] or evidence["attempt"]!=attempt or not (artifact.get("tests_passed") is True or artifact.get("patch_verified") is True)
                    or candidate["passed"] is not True
                    or candidate["repository"]!=self.cfg["repository"] or artifact["repository"]!=candidate["repository"]
                    or candidate.get("base_branch")!=self.cfg["base_branch"]
                    or digest!=candidate["digest"] or hashlib.sha256(artifact["body"].encode()).hexdigest()!=row["body_hash"]):
                raise Conflict("Approval and verified evidence do not match")
            from enterprise.policy import authorize_publish
            authorize_publish(c,rid,user,approval,candidate)
            c.execute("INSERT OR IGNORE INTO coding_publications(run,attempt,digest,created,repository) VALUES(?,?,?,?,?)",
                      (rid,attempt,digest,int(time.time()),candidate["repository"].lower()))
            intent = c.execute("SELECT * FROM coding_publications WHERE run=?",(rid,)).fetchone()
            if intent["digest"]!=digest or intent["attempt"]!=attempt:
                raise Conflict("A different candidate already has a publication receipt")
            if intent["number"]:
                return dict(number=intent["number"],url=intent["url"])
            issue = issue_for_run(c,rid,self.cfg["repository"])
            record = dict(id=rid, issue=issue, issue_title=issue_title(c,rid) if issue is not None else None,
                          digest=candidate["digest"], tests_passed=artifact["tests_passed"],
                          verification=candidate.get("verification"), check_name=candidate.get("check_name"),
                          model=candidate.get("model"), wall_seconds=candidate.get("wall_seconds"),
                          usage=reported_usage(c, rid, attempt))
        api = self.api_factory(self.cfg)
        api.authenticate()
        number,head = open_draft(api,self.cfg,self.coding["checkout"],candidate,rid,intent["created"],record)
        number=int(number)
        url=f"https://github.com/{self.cfg['repository']}/pull/{number}"
        with db(self.path) as c:
            from enterprise.policy import bound, audit
            binding=bound(c,rid)
            if binding and not c.execute("SELECT number FROM coding_publications WHERE run=?",(rid,)).fetchone()[0]:
                audit(c,user["id"],"publish",binding["version"],{"pr":number,"digest":digest},rid)
            c.execute("UPDATE coding_publications SET number=?,url=?,head=? WHERE run=?",(number,url,head,rid))
            c.execute("UPDATE outcomes SET pr_number=?,url=? WHERE run_id=? AND ordinal=?",
                      (number,url,rid,approval["ordinal"]))
        return dict(number=number,url=url)

    def webhook(self, headers, body, secret, wake_issues=None):
        sig = "sha256="+hmac.new(secret,body,hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig,headers.get("X-Hub-Signature-256","")):
            raise PermissionError("Invalid webhook signature")
        event = headers.get("X-GitHub-Event")
        if event not in ("pull_request", "issues"):
            return {"accepted":False}
        key=str(uuid.UUID(headers.get("X-GitHub-Delivery","")))
        payload=json.loads(body)
        if payload["repository"]["full_name"].lower()!=self.cfg["repository"].lower():
            return {"accepted":False}
        installation = (payload.get("installation") or {}).get("id")
        if self.cfg.get("auth_method") == "pat":
            source_matches = installation is None
        else:
            source_matches = installation is not None and str(installation) == str(self.cfg.get("installation_id"))
        if event == "issues":
            if (not wake_issues or not source_matches
                    or payload.get("action") not in ("opened","reopened","labeled","unlabeled","closed","edited")):
                return {"accepted":False}
            labels = [label["name"] for label in payload["issue"]["labels"]]
            if payload.get("label"):
                labels.append(payload["label"]["name"])
            return wake_issues(key, self.cfg["repository"], labels)
        pr=payload["pull_request"]
        queued = False
        if (wake_issues and source_matches
                and payload.get("action") in ("opened","reopened","synchronize","labeled","unlabeled","ready_for_review","closed","converted_to_draft")):
            labels = [v["name"] for v in pr.get("labels",[])]
            if payload.get("label"):
                labels.append(payload["label"]["name"])
            queued = wake_issues(key,self.cfg["repository"],labels,"pr-review")["accepted"]
        if (pr["head"].get("repo") or {}).get("full_name","").lower()!=self.cfg["repository"].lower():
            return {"accepted":queued}
        with db(self.path) as c:
            row=c.execute("SELECT run,digest FROM coding_publications WHERE number=? AND repository=?",(pr["number"],self.cfg["repository"].lower())).fetchone()
            if not row:
                return {"accepted":queued}
            issue = issue_for_run(c,row["run"],self.cfg["repository"])
            # A PR published before #75 keeps its run-and-digest head; its deliveries must still be recorded.
            branches = publication_branches(row["run"],row["digest"],issue,
                                            issue_title(c,row["run"]) if issue is not None else None)
            if pr["head"]["ref"] not in branches:
                return {"accepted":queued}
            c.execute("INSERT OR IGNORE INTO coding_deliveries(id,run,action,head,at) VALUES(?,?,?,?,?)",
                      (key,row["run"],payload["action"],pr["head"]["sha"],int(time.time())))
        if (payload["action"] == "closed" and pr.get("merged") is True
                and (pr.get("base") or {}).get("ref") == self.cfg["base_branch"]):
            self.move_pin(pr.get("merge_commit_sha"))
        return {"accepted":True}

    def move_pin(self, commit):
        """Pin the coding profile to a self-build merge commit; on failure refuse publication and raise."""
        from .hermes_coding import CodingError, move_pin
        branch = self.cfg["base_branch"]
        try:
            move_pin(self.coding, commit, branch, self.profile_file)
        except CodingError:
            self.cfg["pin_move_failed"] = dict(revision=self.coding.get("revision"), tip=commit, base_branch=branch)
            logging.getLogger(__name__).exception("Could not move the pinned revision to merge commit %s", commit)
            raise
        self.cfg.pop("pin_move_failed", None)
        self.cfg.pop("revision_lag", None)
