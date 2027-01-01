"""The flywheel command: set up, start and inspect one install from anywhere.

    flywheel setup --repo owner/repository --github-token "$GITHUB_TOKEN"
    flywheel status
    flywheel doctor

`setup` and `start` hand their arguments to the scripts that already own them
(`scripts/setup.py` and `scripts/dev.py`), so there is one implementation of each step.
`evolve run` uses the install's saved worker profile.
"""
from __future__ import annotations

import argparse
import os
import sys
import types

from . import commands, install as installation, status as inspection
from .context import DEFAULT_HUB_PORT, DEFAULT_LOCAL_PORT, CommandError, version as installed_version

PASSTHROUGH = {"setup": commands.setup, "start": commands.start}

EPILOG = """\
examples:
  flywheel setup --repo owner/repository --github-token "$GITHUB_TOKEN"
  flywheel setup --checkout ~/code/widgets --model endpoint --endpoint-url http://127.0.0.1:11434/v1
  flywheel status
  flywheel doctor
  flywheel install
  flywheel start

Anything after `setup` or `start` goes to the script that runs it, so `flywheel setup --help`
prints the setup options and `flywheel start --help` prints the launcher options.
"""


def parser():
    root = argparse.ArgumentParser(
        prog="flywheel",
        description="Set up, start and inspect this Flywheel install.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    root.add_argument("--version", action="version", version=f"flywheel {installed_version()}")
    subcommands = root.add_subparsers(dest="command", metavar="<command>")

    def passthrough(name, summary):
        # Listed here for discovery; main() hands these two to their own scripts before
        # argparse sees them, so every option including --help belongs to that script.
        subcommands.add_parser(name, help=summary, description=summary, add_help=False)

    passthrough("setup", "Connect a repository, a model, draft pull requests and a work source.")
    passthrough("start", "Start the local and central consoles in this folder.")

    status = subcommands.add_parser("status", help="Show what is configured and what is running.")
    status.add_argument("--local-port", type=int, default=DEFAULT_LOCAL_PORT, help="Port of the local console")
    status.add_argument("--hub-port", type=int, default=DEFAULT_HUB_PORT, help="Port of the central console")
    status.add_argument("--links", action="store_true", help="Print the sign-in links, with their tokens")
    status.add_argument("--json", action="store_true", help="Print the same facts as JSON")
    status.set_defaults(handler=inspection.status)

    doctor = subcommands.add_parser("doctor", help="Check this machine and this install, with one fix per problem.")
    doctor.add_argument("--engine", choices=["docker", "podman"], help="Only look for this container engine")
    doctor.add_argument("--local-port", type=int, default=DEFAULT_LOCAL_PORT, help="Port the local console will use")
    doctor.add_argument("--hub-port", type=int, default=DEFAULT_HUB_PORT, help="Port the central console will use")
    doctor.set_defaults(handler=inspection.doctor)

    install = subcommands.add_parser("install", help="Put the flywheel command on PATH.")
    install.add_argument("--dir", help="Folder for the launcher (default: ~/.local/bin)")
    install.add_argument("--force", action="store_true", help="Replace a launcher that is already there")
    install.set_defaults(handler=installation.install)

    upgrade = subcommands.add_parser("upgrade", help="Download and install the newest published release.")
    upgrade.add_argument("--check", action="store_true", help="Report the newest release without installing it")
    upgrade.add_argument("--force", action="store_true", help="Install even when this version is already here")
    upgrade.add_argument("--dir", help="Folder for the unpacked release (default: ~/.local/share/flywheel)")
    upgrade.add_argument("--launcher-dir", help="Folder for the launcher (default: ~/.local/bin)")
    upgrade.add_argument("--github-token", default=os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN"),
                         help="Token for a private repository, or a higher GitHub rate limit")
    upgrade.set_defaults(handler=installation.upgrade)

    subcommands.add_parser("pause", help="Stop starting new runs; the console keeps running.").set_defaults(
        handler=commands.pause)
    subcommands.add_parser("resume", help="Allow new runs again.").set_defaults(handler=commands.resume)
    subcommands.add_parser("version", help="Print the installed version and where it lives.").set_defaults(
        handler=commands.version)

    evolve = subcommands.add_parser("evolve", help="Run an evolution job from the saved worker profile.")
    actions = evolve.add_subparsers(dest="action", metavar="<action>", required=True)
    run = actions.add_parser("run", help="Run a job and prepare its winner for review.", allow_abbrev=False)
    run.add_argument("spec", help="Path to a trusted JSON job spec (its evaluator and gate run locally)")
    run.add_argument("--log", help="Job database (default: .flywheel/evolve/jobs.sqlite in the install)")
    run.add_argument("--out", help="Hand-off directory (default: .flywheel/evolve/<job-id> in the install)")
    run.set_defaults(handler=commands.evolve_run)
    publish = actions.add_parser("publish", help="Publish a reviewed skill or prompt and a new pinned template.")
    publish.add_argument("directory", help="Confirmed step output")
    publish.add_argument("--template", required=True, help="Workflow template JSON")
    publish.add_argument("--index", type=int, default=0, help="Zero-based agent step index")
    publish.add_argument("--hub", default="http://127.0.0.1:7400")
    publish.set_defaults(handler=commands.evolve_publish)
    step = actions.add_parser("step", help="Run a pinned evolution workflow step and write review artifacts.")
    step.add_argument("spec", help="Trusted step JSON. Input files resolve relative to this file.")
    step.add_argument("--profile", help="Worker profile. Enables measured seat calls.")
    mine = actions.add_parser("mine", help="Verify historical regression tasks in an isolated container.")
    mine.add_argument("--single", action="store_true", help="Mine only the selected fix as held-out evidence.")
    mine.add_argument("--limit", type=int, default=60)
    mine.add_argument("--scan", type=int, default=500)
    mine.add_argument("--heldout", type=float, default=0.25)
    mine.add_argument("--timeout", type=int, default=30)
    for action in (mine, step):
        action.add_argument("--repo", default=".", help="Local Git checkout")
        action.add_argument("--revision", default="HEAD", help="Commit to pin at start")
        action.add_argument("--image", required=action is mine, help="Local image by digest or sha256 ID")
        action.add_argument("--engine", choices=["docker", "podman"], default="docker")
        action.add_argument("--out", help="New directory for the report and evidence")
        action.set_defaults(handler=commands.evolution_step)
    return root


def main(argv=None):
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] in PASSTHROUGH:
        return dispatch(PASSTHROUGH[arguments[0]], types.SimpleNamespace(rest=arguments[1:]))
    root = parser()
    args = root.parse_args(arguments)
    handler = getattr(args, "handler", None)
    if handler is None:
        root.print_help()
        return 0
    return dispatch(handler, args)


def dispatch(handler, args):
    try:
        return handler(args) or 0
    except CommandError as error:
        print(f"flywheel: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
