"""Run a spec's evaluator locally. Environment scrubbing is not a sandbox."""

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

from .spec import Spec


_STDERR_LIMIT = 2000


class EvaluationError(RuntimeError):
    """The evaluator did not produce a usable score."""

    def __init__(self, message: str, stderr: bytes | str | None = None):
        if isinstance(stderr, str):
            stderr = stderr.encode("utf-8", errors="replace")
        self.stderr_tail = (stderr or b"")[-_STDERR_LIMIT:].decode("utf-8", errors="replace")
        super().__init__(f"{message}\nstderr tail:\n{self.stderr_tail}" if self.stderr_tail else message)


class InstrumentError(EvaluationError):
    """The evaluator scored in a different unit than the spec requires."""


@dataclass(frozen=True)
class Evaluation:
    combined_score: float
    scores: list[float]
    unit: str
    cases: list[dict[str, str | int]]
    wall_seconds: float
    passed: bool = False  # Only a confirmation command reports this.


def _run(command, *, cwd, env, timeout):
    # A file lets us read only the tail and wait on the process without waiting
    # for EOF on pipes that a descendant might still hold open.
    with tempfile.TemporaryFile() as stderr:
        def tail():
            fd = stderr.fileno()
            return os.pread(fd, _STDERR_LIMIT, max(0, os.fstat(fd).st_size - _STDERR_LIMIT))

        with subprocess.Popen(
            command, cwd=cwd, env=env, start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr,
        ) as process:
            try:
                status = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass  # The group exited just as the timeout fired.
                process.wait()
                raise subprocess.TimeoutExpired(command, timeout, stderr=tail()) from exc
        return subprocess.CompletedProcess(command, status, stderr=tail())


def _reject_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def _unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise ValueError(f"duplicate JSON field {key!r}")
        fields[key] = value
    return fields


def _read_score(path, expected_unit, stderr):
    try:
        if not path.is_file():
            raise ValueError("missing or not a regular file")
        data = json.loads(
            path.read_text(encoding="utf-8"), parse_constant=_reject_constant,
            object_pairs_hook=_unique_fields,
        )
    except (OSError, ValueError, RecursionError) as exc:
        raise EvaluationError(f"unusable score.json: {exc}", stderr) from exc

    if not isinstance(data, dict) or not {"unit", "combined_score", "cases"} <= data.keys():
        raise EvaluationError("score.json requires unit, combined_score and cases", stderr)
    unit = data["unit"]
    if not isinstance(unit, str):
        raise EvaluationError("score.json unit must be a string", stderr)
    if unit != expected_unit:
        raise InstrumentError(f"evaluator unit {unit!r} does not match {expected_unit!r}", stderr)

    score = data["combined_score"]
    try:
        if type(score) not in (int, float) or not math.isfinite(score):
            raise ValueError
    except (ValueError, OverflowError) as exc:
        raise EvaluationError("score.json combined_score must be a finite number", stderr) from exc

    cases = data["cases"]
    if not isinstance(cases, list):
        raise EvaluationError("score.json cases must be a list", stderr)
    for index, row in enumerate(cases):
        if (
            not isinstance(row, dict) or row.keys() != {"id", "found", "tokens"}
            or not isinstance(row["id"], str)
            or type(row["found"]) is not int or type(row["tokens"]) is not int
        ):
            raise EvaluationError(f"score.json cases[{index}] must contain id, found and tokens", stderr)
    return float(score), cases, data.get("passed") is True


def evaluate(spec: Spec, program_path: str | Path, *, workdir: str | Path, runner=None) -> Evaluation:
    """Run in workdir with a fresh output directory and home for each repeat.

    Append --program and --out to the command and read score.json from --out.
    The candidate path is relative to the caller's cwd if not absolute. An
    injected runner takes (command, *, cwd, env, timeout) and returns a
    subprocess.CompletedProcess with stderr (bytes, text or None).
    Cases come from the median-ranked repeat (the lower middle for even counts).
    """
    evaluator = spec.evaluator
    run = _run if runner is None else runner
    cwd = Path(workdir).resolve()
    program = str(Path(program_path).absolute())
    start = time.monotonic()
    scores = []
    cases = []
    passes = []
    for _ in range(evaluator.repeats):
        with tempfile.TemporaryDirectory(prefix="evolve-") as temporary:
            home = Path(temporary) / "home"
            out = Path(temporary) / "out"
            home.mkdir()
            out.mkdir()
            env = {"PATH": os.defpath, "HOME": str(home), "TMPDIR": str(home), "LANG": "C.UTF-8"}
            command = [*evaluator.command, "--program", program, "--out", str(out)]
            try:
                result = run(command, cwd=cwd, env=env, timeout=evaluator.timeout_seconds)
            except subprocess.TimeoutExpired as exc:
                raise EvaluationError(
                    f"evaluator timed out (timeout: {evaluator.timeout_seconds} seconds)", exc.stderr,
                ) from exc
            except (OSError, ValueError) as exc:
                raise EvaluationError(f"could not run evaluator: {exc}") from exc
            if result.returncode:
                raise EvaluationError(f"evaluator exited with status {result.returncode}", result.stderr)
            score, rows, passed = _read_score(out / "score.json", evaluator.unit, result.stderr)
            scores.append(score)
            cases.append(rows)
            passes.append(passed)

    order = sorted(range(len(scores)), key=scores.__getitem__)
    lower = order[(len(order) - 1) // 2]
    median = scores[lower]
    if len(order) % 2 == 0:
        upper = scores[order[len(order) // 2]]
        total = median + upper
        median = total / 2 if math.isfinite(total) else median / 2 + upper / 2
    return Evaluation(median, scores, evaluator.unit, cases[lower], time.monotonic() - start, all(passes))


def integrity(spec: Spec) -> str:
    """Hash the image and, if present, the file named by the first command element.

    Relative file names are interpreted in the caller's cwd, not searched on PATH.
    Use an absolute evaluator path when running it in a different directory.
    """
    evaluator = spec.evaluator
    command_file = Path(evaluator.command[0])
    file_hash = None
    if command_file.is_file():
        digest = hashlib.sha256()
        with command_file.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                digest.update(block)
        file_hash = digest.hexdigest()
    identity = json.dumps([evaluator.image, file_hash]).encode("utf-8")
    return hashlib.sha256(identity).hexdigest()
