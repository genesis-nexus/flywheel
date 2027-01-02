"""Where this Flywheel install lives, what it already knows, and how to run its own scripts.

Every command works from the install root rather than the current directory, so `flywheel status`
answers the same question from anywhere. Nothing here prints a token: the launcher owns the
sign-in links, and status only builds one when it is asked for links.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
STATE_DIR = ".flywheel"
DEFAULT_LOCAL_PORT = 7401
DEFAULT_HUB_PORT = 7400
PLAN_MODELS = ("chatgpt", "copilot")
MINIMUM_PYTHON = (3, 12)


class CommandError(Exception):
    """A command that cannot finish, carrying the one sentence that names the fix."""


def state() -> Path:
    return ROOT / STATE_DIR


def version() -> str:
    """The version this install reports. Written at package time so an archive answers on its own."""
    try:
        return (ROOT / "VERSION").read_text(encoding="utf-8").strip() or "unknown"
    except OSError:
        return "unknown"


def read_json(path):
    """Return the parsed file, or None when it is not there."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def python_ok() -> bool:
    return sys.version_info >= MINIMUM_PYTHON


def python_version() -> str:
    return "%d.%d.%d" % sys.version_info[:3]


def container_engine(preferred=None):
    """The container engine to use, installed or not."""
    for name in ([preferred] if preferred else []) + ["docker", "podman"]:
        if shutil.which(name):
            return name
    return None


def engine_running(engine) -> bool:
    if not engine:
        return False
    try:
        return subprocess.run([engine, "info"], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=20).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def console_answers(port, timeout=1.5) -> bool:
    """True when a console is listening. A console that wants a sign-in answers 401 and still counts."""
    try:
        with urlopen(f"http://127.0.0.1:{port}/", timeout=timeout) as response:
            return response.status < 500
    except HTTPError as error:
        return error.code < 500
    except (URLError, OSError, ValueError):
        return False


def port_free(port) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def run_script(script, argv, env=None):
    """Hand the rest of the command line to the script that already owns it."""
    path = ROOT / "scripts" / script
    if not path.is_file():
        raise CommandError(f"{path} is missing. Extract the archive again, "
                           "or run this command from a Flywheel checkout.")
    return subprocess.call([sys.executable, str(path), *argv], cwd=ROOT, env=env)
