"""Commands that hand work to the scripts already in this install."""
from __future__ import annotations

from .context import ROOT, run_script, state, version as installed_version


def setup(args):
    """Connect a repository, model, publisher and work source, then start the console."""
    return run_script("setup.py", args.rest)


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
