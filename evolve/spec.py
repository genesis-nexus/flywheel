"""Parse an evolve search spec without running the search or its commands."""

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path, PureWindowsPath
import re
import sys


class SpecError(ValueError):
    """A spec or its program failed validation."""


@dataclass(frozen=True)
class Evaluator:
    image: str
    command: list[str]
    unit: str
    timeout_seconds: int
    repeats: int


@dataclass(frozen=True)
class Gate:
    command: list[str]
    required: bool


@dataclass(frozen=True)
class Confirm:
    """A final check on fresh cases. The command owns the pass rule and reports it in score.json."""

    command: list[str]


@dataclass(frozen=True)
class Spec:
    repository: str
    base_revision: str
    program: str
    evaluator: Evaluator
    gate: Gate
    direction: str
    budget: dict[str, int]
    confirm: Confirm | None = None

    def as_dict(self) -> dict:
        """Return the validated fields in JSON-ready form."""
        data = asdict(self)
        if self.confirm is None:
            del data["confirm"]
        return data


_BUDGET_LIMITS = {
    "candidates": 500,
    "wall_clock_minutes": 1440,
    "max_model_calls": 10000,
    "max_total_tokens": 50000000,
}


def _object(value, field: str) -> dict:
    if not isinstance(value, dict):
        raise SpecError(f"{field} must be a JSON object")
    return value


def _matches(value, pattern: str) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _command(value, field: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(
        isinstance(arg, str) and arg for arg in value
    ):
        raise SpecError(f"{field} must be a non-empty list of non-empty strings")
    return value


def _bounded_int(value, field: str, ceiling: int) -> int:
    if type(value) is not int or not 1 <= value <= ceiling:
        raise SpecError(f"{field} must be an integer from 1 to {ceiling}")
    return value


def load(path: str | Path) -> Spec:
    """Read a JSON spec and validate the fields needed by an evolve job."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except UnicodeError as exc:
        raise SpecError("spec must be UTF-8 JSON") from exc
    except (OSError, ValueError) as exc:
        raise SpecError("spec must be a readable file") from exc
    try:
        parsed = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise SpecError("spec must contain valid JSON") from exc
    data = _object(parsed, "spec")

    repository = data.get("repository")
    if not _matches(repository, r"[^/\s]+/[^/\s]+"):
        raise SpecError("repository must be owner/name with both parts non-empty")
    base_revision = data.get("base_revision")
    if not _matches(base_revision, r"[0-9a-f]{40}"):
        raise SpecError("base_revision must be 40 lowercase hex characters")
    program = data.get("program")
    if (
        not isinstance(program, str)
        or not program.endswith(".py")
        or "\0" in program
        or program.startswith("/")
        or PureWindowsPath(program).anchor
        or ".." in PureWindowsPath(program).parts
    ):
        raise SpecError("program must be a repository-relative .py path without '..' segments")

    evaluator = _object(data.get("evaluator"), "evaluator")
    image = evaluator.get("image")
    if not _matches(image, r"[^@\s]+@sha256:[0-9a-fA-F]{64}"):
        raise SpecError(
            "evaluator.image must be pinned by digest (…@sha256:<64 hex>); a tag alone is refused"
        )
    command = _command(evaluator.get("command"), "evaluator.command")
    unit = evaluator.get("unit")
    if unit not in ("o200k_base_tokens", "utf8_bytes"):
        raise SpecError("evaluator.unit must be o200k_base_tokens or utf8_bytes")
    timeout = _bounded_int(evaluator.get("timeout_seconds"), "evaluator.timeout_seconds", 3600)
    repeats = _bounded_int(evaluator.get("repeats"), "evaluator.repeats", 5)

    gate = _object(data.get("gate"), "gate")
    gate_command = _command(gate.get("command"), "gate.command")
    if gate.get("required") is not True:
        raise SpecError("gate.required must be true")
    if data.get("direction") != "maximize":
        raise SpecError("direction must be maximize")

    confirm = None
    if "confirm" in data:
        fields = _object(data["confirm"], "confirm")
        confirm = Confirm(_command(fields.get("command"), "confirm.command"))
        if len(fields) != 1:
            raise SpecError("confirm must contain only command; the command decides what passes")

    budget = _object(data.get("budget"), "budget")
    limits = {
        field: _bounded_int(budget[field], f"budget.{field}", ceiling)
        for field, ceiling in _BUDGET_LIMITS.items()
        if field in budget
    }
    if not limits:
        raise SpecError(
            "budget must set at least one of candidates, wall_clock_minutes, max_model_calls, or max_total_tokens"
        )
    for field in budget:
        if field not in _BUDGET_LIMITS:
            raise SpecError(f"budget field {field!a} must be a supported ceiling")

    return Spec(
        repository, base_revision, program,
        Evaluator(image, command, unit, timeout, repeats),
        Gate(gate_command, True), "maximize", limits, confirm,
    )


BLOCK_START = "EVOLVE-BLOCK-START"
BLOCK_END = "EVOLVE-BLOCK-END"


def _region_spans(lines: list[str]) -> list[tuple[int, int]]:
    """Return the zero-based, inclusive marker indices for each region."""
    spans = []
    start = None
    for index, line in enumerate(lines):
        marker = line.strip().removeprefix("#").strip()
        if marker == BLOCK_START:
            if start is not None:
                raise SpecError(f"program must not nest {BLOCK_START} markers (line {index + 1})")
            start = index
        elif marker == BLOCK_END:
            if start is None:
                raise SpecError(
                    f"program must not place {BLOCK_END} without an open {BLOCK_START} (line {index + 1})"
                )
            spans.append((start, index))
            start = None
    if start is not None:
        raise SpecError(f"program must close each {BLOCK_START} with {BLOCK_END} (line {start + 1})")
    if not spans:
        raise SpecError(f"program must contain at least one {BLOCK_START}/{BLOCK_END} pair (line 1)")
    return spans


def _check_program(spec: Spec, checkout: str) -> None:
    try:
        root = Path(checkout).resolve()
        path = (root / spec.program).resolve()
        if not path.is_relative_to(root):
            raise SpecError("program must resolve inside the checkout")
        if not path.is_file():
            raise SpecError("program must be a readable file in the checkout")
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError, RuntimeError) as exc:
        raise SpecError("program must be a readable UTF-8 file in the checkout") from exc

    _region_spans(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="JSON spec to validate")
    parser.add_argument("--check-program", metavar="CHECKOUT", help="also check the program markers")
    args = parser.parse_args(argv)
    try:
        spec = load(args.path)
        if args.check_program is not None:
            _check_program(spec, args.check_program)
    except SpecError as exc:
        print(exc, file=sys.stderr)
        return 2
    print(json.dumps(spec.as_dict(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
