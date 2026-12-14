"""Discover the repositories visible to an intake credential on GitHub."""
import re
import subprocess

from runner.publisher import GitHub, RemoteError

REPOSITORY = re.compile(r"[A-Za-z0-9-]+/(?!\.{1,2}$)[A-Za-z0-9_.-]+")


def pages(api, path, token, key=None):
    page = 1
    previous_pages = set()
    while True:
        result = api.request("GET", f"{path}?per_page=100&page={page}", token=token)
        rows = result[key] if key else result
        if not isinstance(rows, list):
            raise ValueError("GitHub returned an unreadable repository list. Try again.")
        if len(rows) == 100:
            ids = tuple(row.get("id", row.get("full_name")) for row in rows)
            if ids in previous_pages:
                raise ValueError("GitHub repeated a page. Reload the repository list.")
            previous_pages.add(ids)
        yield from rows
        if len(rows) < 100:
            return
        page += 1


def installation_token(api, installation, permissions, repository=None):
    scope = {"permissions":permissions}
    if repository:
        scope["repositories"] = [repository.partition("/")[2]]
    return api.request("POST", f"/app/installations/{installation}/access_tokens",
                       scope, token=api.app_token())["token"]


def discover(profile):
    api = GitHub(profile)
    installations = {}
    names = set()

    def read(rows, installation=None):
        for row in rows:
            name = row["full_name"]
            if not isinstance(name, str) or not REPOSITORY.fullmatch(name):
                raise ValueError("GitHub returned an invalid repository name. Try again.")
            names.add(name)
            if installation is not None:
                installations[name] = installation

    try:
        if profile["auth_method"] == "app":
            for install in pages(api, "/app/installations", api.app_token()):
                if not install.get("suspended_at"):
                    token = installation_token(api, install["id"], {"metadata":"read"})
                    read(pages(api, "/installation/repositories", token, "repositories"), install["id"])
        else:
            read(pages(api, "/user/repos", profile["token"]))
    except RemoteError as error:
        raise ValueError(f"GitHub returned HTTP {error.status}. Check the credential and its repository access, then try again.") from None
    except FileNotFoundError:
        raise ValueError("Install OpenSSL on the launcher to connect a GitHub App.") from None
    except subprocess.SubprocessError:
        raise ValueError("Check that the private key belongs to this GitHub App.") from None
    except (OSError, KeyError, TypeError):
        raise ValueError("Could not load repositories from GitHub. Check the connection and try again.") from None
    profile["resources"] = sorted(names, key=str.casefold)
    if profile["auth_method"] == "app":
        profile["installations"] = installations


def app_read_token(profile, source):
    repository = source["selector"]
    install = profile["installations"].get(repository)
    if not install:
        raise ValueError("Reload repositories for this connection and select an available repository.")
    permissions = {"issues":"issues", "pulls":"pull_requests", "dependabot":"dependabot_alerts",
                   "scanning":"security_events"}
    permission = permissions.get(source["kind"])
    if not permission:
        raise ValueError("Choose a repository-based source for this GitHub App.")
    try:
        return installation_token(GitHub(profile), install, {permission:"read"}, repository)
    except RemoteError as error:
        raise ValueError(f"GitHub returned HTTP {error.status}. Check the App installation and its read permissions.") from None
