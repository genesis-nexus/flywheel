"""Offline Jira observations, deterministic Git history and provider doubles."""

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent


def docker_skip_reason():
    """Say why Docker acceptance cannot run on this machine; CI never skips it."""
    if os.environ.get("CI"):
        return None
    from isolation import DOCKER
    try:
        subprocess.run(DOCKER + ["info"], check=True, timeout=30,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return "Docker is unavailable here. CI runs this check; set CI=1 to require it locally."
    return None


def jira_profile():
    return json.loads((ROOT / "jira.json").read_text(encoding="utf-8"))


def jira_pages():
    profile = jira_profile()
    for changes in profile["observations"]:
        issue = deepcopy(profile["issue"])
        issue["fields"].update(changes)
        yield {"isLast": True, "issues": [issue]}


def git(repo, *args):
    # Isolate object IDs and checkout bytes from host identity, templates and filters.
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "TMPDIR", "TEMP") if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_ATTR_NOSYSTEM="1", GIT_DEFAULT_HASH="sha1",
               GIT_AUTHOR_NAME="Fixture", GIT_AUTHOR_EMAIL="fixture@example.invalid",
               GIT_COMMITTER_NAME="Fixture", GIT_COMMITTER_EMAIL="fixture@example.invalid",
               GIT_AUTHOR_DATE="2024-01-01T00:00:00Z", GIT_COMMITTER_DATE="2024-01-01T00:00:00Z")
    result = subprocess.run(
        ["git", "-c", "core.autocrlf=false", "-c", "core.fileMode=false", *args],
        cwd=repo, env=env, capture_output=True, text=True, check=True,
    )
    return result.stdout.strip()


def create_repository(repo):
    """Create a fresh repo with main at base and fixture/fixed at the known fix."""
    repo = Path(repo).resolve()
    repo.mkdir(parents=True, exist_ok=True)
    if any(repo.iterdir()):
        raise ValueError("Fixture destination must be empty")
    git(repo, "init", "--template=")
    git(repo, "symbolic-ref", "HEAD", "refs/heads/main")
    source = repo / "business_days.py"
    source.write_bytes((ROOT / source.name).read_text(encoding="utf-8").encode("utf-8"))
    git(repo, "add", "--chmod=-x", source.name)
    git(repo, "commit", "-m", "Reproduce Saturday counting defect")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-b", "fixture/fixed")
    git(repo, "apply", str(ROOT / "known-fix.patch"))
    git(repo, "commit", "-am", "Exclude Saturday from business days")
    fixed = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "main")
    test_bytes = (ROOT / "regression.patch").read_text(encoding="utf-8").encode("utf-8")
    return {"repository": "fixture/calendar", "base_sha": base, "fixed_sha": fixed,
            "test_inputs_digest": "sha256:" + hashlib.sha256(test_bytes).hexdigest()}


class HostedGit:
    """One simulated remote repository. Effects survive reconnecting the caller."""

    def __init__(self, base_sha, repository="fixture/calendar", *, drop_once=(), delay=()):
        effects = {"branch_push", "draft_pr"}
        self.drop_once = set(drop_once)
        self.delay = set(delay)
        if (self.drop_once | self.delay) - effects:
            raise ValueError("Unknown fault switch")
        self.repository = repository
        self.branches = {"refs/heads/main": base_sha}
        self.pulls = []
        self.pushes = 0
        self.delayed = []

    def _response(self, effect, receipt):
        receipt = deepcopy(receipt)
        if effect in self.delay:
            self.delayed.append(receipt)
        if effect in self.drop_once:
            self.drop_once.remove(effect)
            raise TimeoutError(effect + " accepted, response lost")
        return None if effect in self.delay else receipt

    def release(self):
        receipts, self.delayed = self.delayed, []
        return receipts

    def observe_branch(self, repository, ref):
        if repository != self.repository:
            raise ValueError("Unknown repository")
        return self.branches.get(ref)

    def inject_conflicting_head(self, ref, head):
        """Simulate another writer moving a branch before receipt verification."""
        self.branches[ref] = head

    def push(self, repository, ref, expected_prior, head):
        current = self.observe_branch(repository, ref)
        if current == head:
            return {"effect": "branch_push", "status": "confirmed", "head_sha": head}
        if current != expected_prior:
            return {"effect": "branch_push", "status": "conflict", "head_sha": current}
        self.branches[ref] = head
        self.pushes += 1
        return self._response("branch_push", {"effect": "branch_push", "status": "confirmed", "head_sha": head})

    def lookup_pr(self, repository, operation, base_ref, base_sha, head_ref, head_sha):
        observed_head = self.observe_branch(repository, head_ref)
        observed_base = self.observe_branch(repository, base_ref)
        if observed_head != head_sha or observed_base != base_sha:
            return {"effect": "draft_pr", "status": "conflict"}
        for pr in self.pulls:
            if pr["head_ref"] == head_ref:
                if (pr["operation"], pr["base_ref"], pr["base_sha"], pr["head_sha"]) != (
                        operation, base_ref, base_sha, head_sha):
                    return {"effect": "draft_pr", "status": "conflict"}
                return deepcopy(pr)
        return None

    def create_draft(self, repository, operation, base_ref, base_sha, head_ref, head_sha):
        existing = self.lookup_pr(repository, operation, base_ref, base_sha, head_ref, head_sha)
        if existing is not None:
            return existing
        pr = dict(effect="draft_pr", status="confirmed", draft=True, number=len(self.pulls) + 1,
                  repository=repository, operation=operation, base_ref=base_ref, base_sha=base_sha,
                  head_ref=head_ref, head_sha=head_sha)
        self.pulls.append(pr)
        return self._response("draft_pr", pr)


class ProviderUsage:
    def __init__(self, operation, total_cents=24):
        self.report = dict(operation=operation, report_id="fixture-usage-1", total_cents=total_cents, final=True)
        self.available = False

    def lookup(self, operation):
        if self.available and operation == self.report["operation"]:
            return self.report.copy()
        return None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=create_repository.__doc__)
    parser.add_argument("destination", type=Path)
    print(json.dumps(create_repository(parser.parse_args().destination), sort_keys=True))
