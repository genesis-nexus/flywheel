"""Wire a local evolve job to its evaluator, proposer and gate."""

import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile

from . import log
from .engine import Engine, Outcome
from .evaluator import evaluate, integrity
from .proposer import Proposer, Seats
from .spec import Spec, SpecError


_OUTPUT_LIMIT = 2000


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

    log_path = Path(log_path)
    job = log.open_job(log_path, spec, evaluator_digest=integrity(spec))
    try:
        seats = Seats(profile["subscription"]["accounts"], profile["model"], lease=job.id)
        db_path = log_path.with_name(log_path.name + ".program-db")
        proposer = Proposer(spec, base=base, seats=seats, db_path=db_path)
        return Engine(
            spec, base=base, job=job, evaluate=evaluate, propose=proposer.propose,
            gate=gate, paused=paused,
        ).run()
    except BaseException:
        # The engine normally finishes the job itself, including on failure.
        if any(row["id"] == job.id and row["finished_at"] is None for row in log.read_jobs(log_path)):
            job.finish("error")
        raise
    finally:
        job.close()
