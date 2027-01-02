"""Commands that operate on this install and its saved state."""
from __future__ import annotations

from contextlib import closing
import getpass
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

from .context import CommandError, ROOT, read_json, run_script, state, version as installed_version

MODELS = ("chatgpt", "copilot", "endpoint")
ENGINES = ("docker", "podman")


def setup(args):
    """Connect a repository, model, publisher and work source, then start the console."""
    argv, env = args.rest, None
    if not argv and (ROOT / "scripts" / "setup.py").is_file():
        argv, token = ask_setup()
        # A command line is visible in the process list for as long as setup runs, so the
        # token goes over in the environment instead.
        if token:
            env = dict(os.environ, GITHUB_TOKEN=token)
    return run_script("setup.py", argv, env=env)


def ask_setup():
    """Ask for what a first run needs: setup.py options, plus the token to pass by environment."""
    print("No options given, so setup will ask for what a first run needs.")
    argv = ["--repo", ask("Repository (owner/repository): ")]
    token = ask_secret("GitHub token (empty uses GITHUB_TOKEN from the environment): ")
    argv += ["--model", ask("Model connection [chatgpt/copilot/endpoint] (default chatgpt): ", "chatgpt", MODELS)]
    if all(shutil.which(engine) for engine in ENGINES):
        argv += ["--engine", ask("Container engine [docker/podman] (default docker): ", "docker", ENGINES)]
    return argv, token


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


def evolve_run(args):
    """Run a spec against the installed worker's pinned checkout and hand off its winner."""
    install_state = state()
    try:
        profile = read_json(install_state / "hermes-worker.json")
    except (OSError, ValueError, RecursionError):
        raise CommandError("Cannot read the saved worker profile; run flywheel setup to restore it.") from None
    if profile is None:
        raise CommandError("Run flywheel setup to save a worker profile before running an evolve job.")
    if not isinstance(profile, dict):
        raise CommandError("The saved worker profile must be a JSON object; run flywheel setup to restore it.")

    try:
        from evolve import spec as specs
    except ModuleNotFoundError as error:
        if error.name != "evolve":
            raise
        raise CommandError("This install does not include evolve; run it from a Flywheel checkout.") from None
    try:
        spec = specs.load(args.spec)
    except specs.SpecError as error:
        raise CommandError(str(error)) from None

    for spec_field, profile_field in (("repository", "repository"), ("base_revision", "revision")):
        requested, saved = getattr(spec, spec_field), profile.get(profile_field)
        if requested != saved:
            raise CommandError(f"Spec {spec_field} {requested!a} does not match saved profile {profile_field} {saved!a}.")
    for field in ("checkout", "verifier_image", "model"):
        if not isinstance(profile.get(field), str) or not profile[field].strip():
            raise CommandError(f"The saved worker profile needs {field} before running an evolve job.")
    if profile.get("container_engine") not in ("docker", "podman"):
        raise CommandError("The saved worker profile must select Docker or Podman as its container_engine.")
    check = profile.get("check")
    if not isinstance(check, str) or (not check.strip() and profile.get("verification") != "patch"):
        raise CommandError("The saved worker profile needs a verifier check or patch verification.")
    subscription = profile.get("subscription")
    accounts = subscription.get("accounts") if isinstance(subscription, dict) else None
    if (not isinstance(accounts, list) or not accounts
            or not all(isinstance(name, str) and name.strip() for name in accounts)):
        raise CommandError("The saved worker profile needs a non-empty subscription.accounts list of coder accounts.")

    from evolve import log, run, winner
    from evolve.proposer import ProposalError, SeatsUnavailable

    base = install_state / profile["checkout"]
    default_dir = install_state / "evolve"
    log_path = Path(args.log).expanduser() if args.log is not None else default_dir / "jobs.sqlite"
    try:
        log_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        before = {row["id"] for row in log.read_jobs(log_path)} if log_path.exists() and log_path.stat().st_size else set()
        outcome = run.run(spec, base=base, log_path=log_path, profile=profile,
                          paused=(install_state / "PAUSE").exists)
        print(f"Stop reason: {outcome.stop_reason}")
        print(f"Candidates: {outcome.candidates}")

        # run closes the job and returns only the outcome. Do not pick the newest
        # job if another run also finished in this log while we were running.
        finished = [row["id"] for row in log.read_jobs(log_path)
                    if row["id"] not in before and row["finished_at"] is not None]
        if len(finished) != 1:
            raise CommandError("Cannot identify the finished job; use a separate --log for each concurrent run.")
        job_id = finished[0]
        out_dir = Path(args.out).expanduser() if args.out is not None else default_dir / job_id
        db = sqlite3.connect(log_path.absolute().as_uri() + "?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        with closing(log.Job(db, job_id)) as job:
            best = job.best()
            if best is None:
                print("Best: none")
            else:
                marker = "#"
                print(f"Best: {marker}{best['ordinal']} (score: {best['score']})")
            hand_off = winner.hand_off(spec, base=base, job=job, profile=profile, out_dir=out_dir)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError, ProposalError, SeatsUnavailable) as error:
        raise CommandError(str(error)) from None

    if hand_off.patch_path is not None:
        print(f"Patch: {hand_off.patch_path}")
    print(f"Verification: {hand_off.verify_path}")
    print(f"Scores: {hand_off.scores_path}")
    if hand_off.first_line:
        print(f"Verifier: {hand_off.first_line}")
    if not hand_off.ok:
        raise CommandError(f"Hand-off failed: {hand_off.reason}")
    return 0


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


def evolution_step(args):
    from uuid import uuid4
    from evolve.workflow import run_step, write_json
    from evolve.workspace import Sandbox
    from evolve.history import mine

    out = Path(args.out).expanduser() if args.out else state() / "evolve" / uuid4().hex
    pause_file = state() / "PAUSE"
    try:
        if args.action == "mine":
            out.mkdir(mode=0o700, parents=True, exist_ok=False)
            summary = mine(args.repo, Sandbox(args.image, args.engine), out / "bank.json",
                           ref=args.revision, single=args.single, limit=args.limit, scan=args.scan,
                           fraction=args.heldout, timeout=args.timeout, paused=pause_file.exists)
            write_json(out / "report.json", summary)
            print(f"Verified {summary['train']} training and {summary['heldout']} held-out tasks")
            print(f"Bank: {out / 'bank.json'}")
            return 0
        result = run_step(args.spec, repo=args.repo, ref=args.revision, output=out, image=args.image,
                          engine=args.engine, profile=args.profile, paused=pause_file.exists)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as exc:
        raise CommandError(str(exc)) from None
    print(f"Report: {out / 'report.json'}")
    if not result["passed"]:
        print(result.get("reason", "Confirmation did not pass"))
        return 2
    print(f"Ready for human review: {out / result['winner']['file']}")
    return 0


def evolve_publish(args):
    import os
    from evolve.publish import publish
    try:
        record = publish(args.directory, args.template, args.index, args.hub, os.getenv("FLYWHEEL_HUB_TOKEN"))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise CommandError(f"Publication failed. Check published.json for partial results. {exc}") from None
    print(f"Revision {record['revision']} pinned in template {record['template_id']}")
