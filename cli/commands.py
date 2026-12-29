"""Commands that operate on this install and its saved state."""
from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess

from .context import CommandError, ROOT, read_json, run_script, state, version as installed_version


def setup(args):
    """Connect a repository, model, publisher and work source, then start the console."""
    return run_script("setup.py", args.rest)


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
    from evolve.evaluator import InstrumentError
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
    except InstrumentError as error:
        raise CommandError(
            "The run finished, but the evaluator reported a score in a different unit than the spec requires"
            f" ({error}), so the seed is unstable and this run's scores should not be trusted. Re-run the same"
            " seed; if it happens again, check that the evaluator image matches the spec's unit."
        ) from None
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
