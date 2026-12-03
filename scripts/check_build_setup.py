"""Check a corporate pilot configuration without logging in, admitting work or publishing."""
import argparse
import json
from pathlib import Path
from urllib.parse import urlsplit
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime/native-build"))
from isolation import Docker, checkout_pack, digest, require
from broker import dependency


def check(directory, worker_host):
    def load(name):
        return json.loads((directory / name).read_text())
    profile = load("profile.json")
    require(profile["base_ref"].startswith("refs/heads/") and profile["argv"]
            and all(isinstance(arg, str) and arg for arg in profile["argv"])
            and type(profile["timeout_seconds"]) is int and 1 <= profile["timeout_seconds"] <= 600,
            "Set a branch ref, candidate command and timeout between 1 and 600 seconds")
    require(type(profile["repository_id"]) is int and profile["repository_id"] > 0
            and re.fullmatch(r"[0-9a-f]{40}", profile["base_sha"])
            and re.fullmatch(r"sha256:[0-9a-f]{64}", profile["image"]), "Pin the repository ID, base SHA and image ID")
    require(profile["criteria"], "Configure at least one regression criterion")
    for criterion in profile["criteria"]:
        test = profile["profiles"][criterion["profile"]]
        require(test["digest"] == criterion["test_inputs_digest"] and re.fullmatch(r"sha256:[a-f0-9]{64}", test["digest"])
                and test["assertion"] == criterion["assertion"], "Match the assertion and test digest")
        require(0 < test["failure_exit"] < 125 and test["failure_line"] and test["pass_line"] and test["argv"],
                "Set the regression command, expected failure exit and base/pass observations")
        if worker_host:
            require(digest(Path(test["patch"]).read_bytes()) == test["digest"], "Regression patch digest mismatch")
    if worker_host:
        Docker().check(profile)
        checkout_pack(profile, profile)
        dependency(profile)
        return
    source = load("source.json")
    connection = load("connections.json")[source["connection"]]
    deployment = connection.get("deployment", "cloud")
    require(deployment in ("cloud", "data_center") and connection["projects"] and connection["token_env"]
            and (deployment != "cloud" or connection.get("email"))
            and (deployment != "data_center" or not connection.get("cloud_id")),
            "Set the Jira deployment, project allowlist and credential reference")
    for endpoint in [connection["site"], profile.get("github_api_url", "https://api.github.com"),
                     profile.get("github_git_url", "https://github.com")]:
        parsed = urlsplit(endpoint)
        require(parsed.scheme == "https" and parsed.hostname and parsed.username is None
                and parsed.password is None and not parsed.query and not parsed.fragment,
                "Use credential-free HTTPS service URLs")
    users = {u["id"]: u for u in load("hub.json")["users"]}
    credentials = [u[k] for u in users.values() for k in ("token", "central_token", "cloud_token", "worker_token") if k in u]
    require(all(isinstance(t, str) and len(t) >= 24 for t in credentials)
            and len(credentials) == len(set(credentials)), "Provision unique hub credentials of at least 24 characters")
    identity = load("identity.json")
    require(identity["keys"] and all(re.fullmatch(r"[A-Za-z0-9_-]{43}", k) for k in identity["keys"].values()),
            "Configure base64url-encoded raw Ed25519 verification keys")
    subjects = set(identity["subjects"].values())
    owner, reviewer = profile["principal"], source["reviewer"]
    require(users[owner]["role"] in ("editor", "admin") and users[reviewer]["role"] != "viewer"
            and {owner, reviewer} <= subjects, "Check hub roles and identity subject mappings")
    require(source["target"] == profile["target"] and users[owner].get(
        {"central": "central_token", "local": "worker_token", "fargate": "cloud_token"}[source["target"]]),
        "Enable the selected target for the owner")
    require(connection["provider"] == source["kind"] == "jira" and source["template"] == "repository-build"
            and profile["connection"] == source["connection"] and profile["repository"] == source["repository"]
            and owner in connection["owners"] and {owner, reviewer} <= set(connection["audience"]),
            "Align the source, connection, audience and build profile")
    require(0 <= profile.get("provider", {}).get("max_cents", 0) <= profile["budget_cents"] <= users[owner]["budget_cents"],
            "Align provider, run and owner spending limits")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory containing the five corporate JSON files")
    parser.add_argument("--worker-host", action="store_true", help="Check only the build profile, local Docker, mirror and test inputs")
    args = parser.parse_args()
    try:
        check(args.directory, args.worker_host)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.exit(1, f"Setup check failed: {exc}\n")
    print("Corporate pilot configuration checks passed.")
