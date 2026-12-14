"""Put the flywheel command on PATH, and move an install onto a newer release.

`install` only writes a launcher: the code, the native binary and the workspace stay in the folder
the archive was extracted into, so nothing here copies or deletes a working install. `upgrade`
downloads a release archive, checks it against its published checksum, unpacks it beside the old
one, carries the workspace over and points the launcher at the new folder. The old folder is left
in place, because deleting the only copy of a workspace to save disk is not a trade worth making.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import sys
import tarfile
import tempfile
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .context import CommandError, ROOT, version

REPOSITORY = "genesis-nexus/flywheel"
API = "https://api.github.com"
PLATFORMS = {
    ("Darwin", "arm64"): "macos-arm64",
    ("Darwin", "x86_64"): "macos-x64",
    ("Linux", "x86_64"): "linux-x64",
}
DEFAULT_LAUNCHER_DIR = Path.home() / ".local" / "bin"
DEFAULT_INSTALL_DIR = Path.home() / ".local" / "share" / "flywheel"


def platform_tag():
    tag = PLATFORMS.get((platform.system(), platform.machine()))
    if tag is None:
        raise CommandError(f"There is no Flywheel archive for {platform.system()} on "
                           f"{platform.machine()} yet. Build from source, or use macOS on Apple "
                           "silicon, macOS on Intel, or Linux on x86_64.")
    return tag


def launcher_text(root, python):
    return f"""#!/bin/sh
# Written by flywheel install. Runs the install at {root}.
PYTHONPATH={shlex.quote(str(root))}${{PYTHONPATH:+:$PYTHONPATH}}
PYTHONSAFEPATH=1
export PYTHONPATH PYTHONSAFEPATH
exec {shlex.quote(python)} -m cli "$@"
"""


def windows_launcher_text(root, python):
    return f"""@echo off
setlocal
set "PYTHONPATH={root};%PYTHONPATH%"
set "PYTHONSAFEPATH=1"
"{python}" -m cli %*
"""


def write_launcher(directory, root=None, force=True):
    """Write the flywheel launcher into a directory that is, or can be put, on PATH."""
    root = Path(root or ROOT)
    directory = Path(directory).expanduser()
    directory.mkdir(parents=True, exist_ok=True)
    windows = os.name == "nt"
    target = directory / ("flywheel.cmd" if windows else "flywheel")
    if target.exists() and not force:
        raise CommandError(f"{target} already exists. Pass --force to replace it, "
                           "or --dir to install the command somewhere else.")
    body = windows_launcher_text(root, sys.executable) if windows else launcher_text(root, sys.executable)
    target.write_text(body, encoding="utf-8")
    if not windows:
        target.chmod(0o755)
    return target


def on_path(directory):
    directory = Path(directory).expanduser().resolve()
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if entry and Path(entry).resolve() == directory:
            return True
    return False


def install(args):
    target = write_launcher(args.dir or DEFAULT_LAUNCHER_DIR, force=args.force)
    print(f"Installed {target}, running flywheel {version()} from {ROOT}.")
    if not on_path(Path(args.dir or DEFAULT_LAUNCHER_DIR)):
        print()
        print("Put that folder on PATH, then open a new terminal:")
        print(f'  export PATH="{Path(args.dir or DEFAULT_LAUNCHER_DIR).expanduser()}:$PATH"')
    else:
        print("It is already on PATH, so `flywheel status` works from any folder.")
    return 0


def request(url, token=None, accept="application/vnd.github+json"):
    headers = {"Accept": accept, "User-Agent": "flywheel-cli"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return Request(url, headers=headers)


def latest_release(token=None):
    try:
        with urlopen(request(f"{API}/repos/{REPOSITORY}/releases/latest", token), timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        if error.code == 404:
            raise CommandError(f"No published release of {REPOSITORY} yet, so there is nothing to "
                               "upgrade to. Download an archive from the releases page instead.") from None
        raise CommandError(f"GitHub answered {error.code} when asked for the latest release.") from None
    except URLError as error:
        raise CommandError(f"Could not reach GitHub: {error.reason}.") from None


def release_version(release):
    return str(release.get("tag_name", "")).strip().lstrip("v")


def asset(release, name):
    for candidate in release.get("assets", []):
        if candidate.get("name") == name:
            return candidate
    raise CommandError(f"Release {release.get('tag_name')} has no {name} asset. "
                       "The release notes list the platforms it includes.")


def download(url, destination, token=None):
    with urlopen(request(url, token, accept="application/octet-stream"), timeout=300) as response:
        destination.write_bytes(response.read())
    return destination


def expected_checksum(text, name):
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            return parts[0].lower()
    raise CommandError(f"The checksum file does not mention {name}.")


def unpack(archive, destination):
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        try:
            tar.extractall(destination, filter="data")
        except TypeError:  # Python before 3.12 has no extraction filter
            tar.extractall(destination)


def carry_workspace(old_root, new_root):
    """Move the workspace settings and run history into the new install, once."""
    source, target = Path(old_root) / ".flywheel", Path(new_root) / ".flywheel"
    if not source.is_dir() or target.exists():
        return None
    shutil.move(str(source), str(target))
    return target


def upgrade(args):
    release = latest_release(args.github_token)
    available = release_version(release)
    current = version()
    if args.check:
        if available and available != current:
            print(f"flywheel {available} is available; this install is {current}.")
            print(f"Install it with: flywheel upgrade")
        else:
            print(f"flywheel {current} is the newest published release.")
        return 0
    if not available:
        raise CommandError("The latest release has no version tag, so there is nothing to upgrade to.")
    if available == current and not args.force:
        print(f"flywheel {current} is already the newest published release.")
        return 0

    tag = release["tag_name"]
    platform_name = platform_tag()
    name = f"flywheel-{available}-{platform_name}.tar.gz"
    destination = Path(args.dir).expanduser() / available if args.dir else DEFAULT_INSTALL_DIR / available
    new_root = destination / f"flywheel-{available}-{platform_name}"
    if (new_root / "flywheel").exists() and not args.force:
        raise CommandError(f"{new_root} already holds {available}. Pass --force to replace it.")
    print(f"Downloading {name} from {tag}.")
    with tempfile.TemporaryDirectory() as scratch:
        archive = download(asset(release, name)["browser_download_url"], Path(scratch) / name, args.github_token)
        sidecar = download(asset(release, name + ".sha256")["browser_download_url"],
                           Path(scratch) / (name + ".sha256"), args.github_token)
        expected = expected_checksum(sidecar.read_text(encoding="utf-8"), name)
        actual = hashlib.sha256(archive.read_bytes()).hexdigest()
        if actual != expected:
            raise CommandError(f"{name} does not match its published checksum. Nothing was installed.")
        unpack(archive, destination)

    if not (new_root / "flywheel").is_file():
        raise CommandError(f"{name} does not contain the flywheel command. Nothing was installed.")
    carried = carry_workspace(ROOT, new_root)
    launcher = write_launcher(args.launcher_dir or DEFAULT_LAUNCHER_DIR, root=new_root)
    print(f"Installed flywheel {available} at {new_root}.")
    if carried:
        print(f"Workspace settings and run history moved to {carried}.")
    print(f"{launcher} now runs {available}.")
    print(f"The previous install is still at {ROOT}; remove it when the new one works.")
    return 0
