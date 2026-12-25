"""Wire a local evolve job to its evaluator, proposer and gate."""

import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import uuid

from . import log
from .engine import Engine, Outcome
from .evaluator import EvaluationError, InstrumentError, _run, evaluate, integrity
from .proposer import ProposalError, Proposer, Seats
from .spec import Spec, SpecError


_OUTPUT_LIMIT = 2000
_SEED_SPREAD_LIMIT = 2.0


class _UnstableSeed(Exception):
    """Abort the job rather than letting the engine classify this as unit drift."""


class _FailedSeed(Exception):
    """Abort the job: with no seed score, every later candidate would spend a model call for nothing."""


def _in_image(image: str, engine: str = "docker"):
    """Return an evaluator runner that executes the spec's command inside its pinned image.

    Candidate code never runs on the host. The container has no network and sees only the
    candidate (read-only) and an empty output directory.
    """
    client = {**os.environ, "LANG": "C.UTF-8"}  # The engine client is trusted; its container gets none of this.
    digest = image.rpartition("@")[2]
    # A locally built image may only be addressable by its bare ID.
    for reference in (image, digest):
        if subprocess.run([engine, "image", "inspect", reference], env=client, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            break
    else:
        raise ValueError(f"Evaluator image {image} is not on this machine; build it and pin its image ID.")

    def runner(command, *, cwd, env, timeout):
        *inner, _, program, _, out = command  # evaluate() appends --program PATH --out PATH
        name = f"flywheel-evolve-{uuid.uuid4().hex}"
        wrapped = [
            engine, "run", "--rm", "--init", "--pull=never", "--name", name, "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=128", "--memory=1g", "--cpus=1",
            "--tmpfs", "/tmp:rw,size=512m,mode=1777", "--user", f"{os.getuid()}:{os.getgid()}",
            "--env", "HOME=/tmp", "--env", "LANG=C.UTF-8",
            "--volume", f"{program}:/candidate/program.py:ro", "--volume", f"{out}:/out", reference,
            *inner, "--program", "/candidate/program.py", "--out", "/out",
        ]
        try:
            return _run(wrapped, cwd=cwd, env=client, timeout=timeout)
        except subprocess.TimeoutExpired:
            # Killing the client does not stop the container.
            subprocess.run([engine, "kill", name], env=client, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            raise

    return runner


def _gate_failure(message: str, output: bytes = b"") -> str:
    tail = " ".join(output.decode("utf-8", errors="replace").splitlines()).strip()
    return f"{message}: {tail}" if tail else message


def _run_gate(spec: Spec, workdir: str | Path) -> str | None:
    timeout = spec.evaluator.timeout_seconds
    # Like the evaluator, spool to a file so a descendant holding the output
    # open cannot stall the timeout, and read only the tail for diagnostics.
    with tempfile.TemporaryDirectory(prefix="evolve-gate-") as home, tempfile.TemporaryFile() as output:
        env = {"PATH": os.defpath, "HOME": home, "TMPDIR": home, "LANG": "C.UTF-8"}
        try:
            with subprocess.Popen(
                spec.gate.command, cwd=workdir, env=env, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
            ) as process:
                try:
                    status = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass  # The group exited just as the timeout fired.
                    process.wait()
                    failure = f"gate timed out (timeout: {timeout} seconds)"
                else:
                    if status == 0:
                        return None
                    failure = f"gate exited with status {status}"
        except (OSError, ValueError) as exc:
            detail = str(exc).encode("utf-8", errors="replace")[-_OUTPUT_LIMIT:]
            return _gate_failure("could not run gate", detail)

        fd = output.fileno()
        tail = os.pread(fd, _OUTPUT_LIMIT, max(0, os.fstat(fd).st_size - _OUTPUT_LIMIT))
        return _gate_failure(failure, tail)


def run(spec: Spec, *, base, log_path, profile, paused=None) -> Outcome:
    """Open a job and run the search with the coding profile's desktop seats."""
    # Spec instances can be constructed directly, bypassing spec.load().
    image = spec.evaluator.image
    if not isinstance(image, str) or not re.fullmatch(r"[^@\s]+@sha256:[0-9a-fA-F]{64}", image):
        raise SpecError("evaluator.image must be pinned by digest (…@sha256:<64 hex>); a tag alone is refused")

    def gate(program_path, workdir):
        # The candidate is already in workdir at spec.program; run the command as written.
        return _run_gate(spec, workdir)

    first_evaluation = True

    def checked_evaluate(spec, program_path, *, workdir):
        nonlocal first_evaluation
        is_seed, first_evaluation = first_evaluation, False
        try:
            result = evaluate(spec, program_path, workdir=workdir, runner=in_image)
        except EvaluationError as error:
            if is_seed and not isinstance(error, InstrumentError):
                raise _FailedSeed(f"Seed could not be scored: {error}") from error
            raise
        if is_seed:
            scores = result.scores
            spread = max(scores) - min(scores)
            # Reject the two-point boundary as well (35, 33, 35).
            if spread >= _SEED_SPREAD_LIMIT:
                raise _UnstableSeed(f"Unstable seed: repeat scores {scores}; spread {spread:g} >= {_SEED_SPREAD_LIMIT:g}")
        return result

    in_image = _in_image(spec.evaluator.image, profile.get("container_engine", "docker"))
    log_path = Path(log_path)
    job = log.open_job(log_path, spec, evaluator_digest=integrity(spec))
    try:
        seats = Seats(profile["subscription"]["accounts"], profile["model"], lease=job.id)
        db_path = log_path.with_name(log_path.name + ".program-db")
        try:
            proposer = Proposer(spec, base=base, seats=seats, db_path=db_path)
        except ImportError:
            raise ProposalError("Install OpenEvolve with pip install -r evolve/requirements.txt.") from None
        try:
            return Engine(
                spec, base=base, job=job, evaluate=checked_evaluate, propose=proposer.propose,
                gate=gate, paused=paused,
            ).run()
        except _FailedSeed as error:
            raise ProposalError(str(error)) from None
        except _UnstableSeed as error:
            # InstrumentError inside the engine means unit drift. Let it finish
            # the job with error before reporting the unstable instrument.
            raise InstrumentError(str(error)) from None
    except BaseException:
        # The engine normally finishes the job itself, including on failure.
        if any(row["id"] == job.id and row["finished_at"] is None for row in log.read_jobs(log_path)):
            job.finish("error")
        raise
    finally:
        job.close()
