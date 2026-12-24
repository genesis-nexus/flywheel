"""Commands that hand work to the scripts already in this install."""
from __future__ import annotations

import getpass
import shutil
import sys

from .context import ROOT, CommandError, run_script, state, version as installed_version

MODELS = ("chatgpt", "copilot", "endpoint")
ENGINES = ("docker", "podman")


def setup(args):
    """Connect a repository, model, publisher and work source, then start the console."""
    argv = args.rest
    if not argv and (ROOT / "scripts" / "setup.py").is_file():
        argv = ask_setup()
    return run_script("setup.py", argv)


def ask_setup():
    """Ask for what a first run needs and return it as setup.py options, exactly as typed."""
    print("No options given, so setup will ask for what a first run needs.")
    argv = ["--repo", ask("Repository (owner/repository): ")]
    token = ask_secret("GitHub token (empty uses GITHUB_TOKEN from the environment): ")
    if token:
        argv += ["--github-token", token]
    argv += ["--model", ask("Model connection [chatgpt/copilot/endpoint] (default chatgpt): ", "chatgpt", MODELS)]
    if all(shutil.which(engine) for engine in ENGINES):
        argv += ["--engine", ask("Container engine [docker/podman] (default docker): ", "docker", ENGINES)]
    return argv


def ask(prompt, default=None, choices=None):
    """Read one answer from stdin; ask again until it is one of the choices."""
    while True:
        answer = read_line(prompt, input).strip() or default
        if answer and (choices is None or answer in choices):
            return answer
        print(f"Answer one of: {', '.join(choices)}." if choices else "An answer is needed.")


def ask_secret(prompt):
    """Read a token without echoing it. getpass needs a terminal; piped input is never echoed anyway."""
    if sys.stdin.isatty():
        return read_line(prompt, getpass.getpass).strip()
    print(prompt, end="", flush=True)
    line = sys.stdin.readline()
    print()
    if not line:
        raise CommandError("setup stopped: no answer was given.")
    return line.strip()


def read_line(prompt, reader):
    try:
        return reader(prompt)
    except EOFError:
        print()
        raise CommandError("setup stopped: no answer was given.") from None


def start(args):
    """Start the local and central consoles in this folder."""
    return run_script("dev.py", args.rest)


def pause(args):
    """Stop starting new runs. Running runs and the console are left alone."""
    file = state() / "PAUSE"
    file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    file.touch()
    print("New runs are paused. Running runs continue, and intake keeps recording items.")
    print("Allow new runs again with: flywheel resume")
    return 0


def resume(args):
    """Allow new runs again."""
    try:
        (state() / "PAUSE").unlink()
    except FileNotFoundError:
        print("New runs were already allowed; nothing changed.")
        return 0
    print("New runs are allowed again.")
    return 0


def version(args):
    """Print the installed version and where it lives."""
    print(f"flywheel {installed_version()}")
    print(f"installed at {ROOT}")
    return 0
