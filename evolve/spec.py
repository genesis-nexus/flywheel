"""Parse and validate an evolve spec without running the search."""

import argparse
from dataclasses import asdict, dataclass
import json
from pathlib import Path, PureWindowsPath
import re
import sys


class SpecError(ValueError):
    """A spec or its program cannot be used for a search."""


@dataclass
class Spec:
    repository: str
    base_revision: str
    program: str
    evaluator: dict
    gate: dict
    direction: str
    budget: dict

    def as_dict(self) -> dict:
        return asdict(self)


_BUDGET_LIMITS = {
    "candidates": 500,
    "wall_clock_minutes": 1440,
    "max_model_calls": 10000,
    "max_total_tokens": 50000000,
}


def _object(value, field):
    if not isinstance(value, dict):
        raise SpecError(f"{field} must be a JSON object")
    return value


def _match(value, field, pattern, rule):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise SpecError(f"{field} {rule}")
    return value


def _command(value, field):
    if not isinstance(value, list) or not value or any(
        not isinstance(arg, str) or not arg for arg in value
    ):
        raise SpecError(f"{field} must be a non-empty list of non-empty strings")
    return value


def _bounded(value, field, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise SpecError(f"{field} must be an integer from 1 to {maximum}")
    return value


def load(path) -> Spec:
    """Read a JSON file and return its validated search fields."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise SpecError("spec must be a readable UTF-8 file") from None
    try:
        decoded = json.loads(text)
    except (ValueError, RecursionError):
        raise SpecError("spec must contain valid JSON") from None
    values = _object(decoded, "spec")

    repository = _match(values.get("repository"), "repository", r"[^/\s]+/[^/\s]+",
                        "must be owner/name with both parts non-empty")
    base_revision = _match(values.get("base_revision"), "base_revision", r"[0-9a-f]{40}",
                           "must be 40 lowercase hex characters")
    program = values.get("program")
    if (not isinstance(program, str) or not program.endswith(".py")
            or program.startswith("/") or ".." in program.split("/")
            or "\x00" in program or "\\" in program or PureWindowsPath(program).drive):
        raise SpecError("program must be a repository-relative .py path with no '..' segment")

    evaluator = _object(values.get("evaluator"), "evaluator")
    image = _match(evaluator.get("image"), "evaluator.image", r"[^@\s]+@sha256:[0-9a-fA-F]{64}",
                   "must be pinned by digest (…@sha256:<64 hex>); a tag alone is refused")
    command = _command(evaluator.get("command"), "evaluator.command")
    unit = evaluator.get("unit")
    if unit not in ("o200k_base_tokens", "utf8_bytes"):
        raise SpecError("evaluator.unit must be o200k_base_tokens or utf8_bytes")
    timeout = _bounded(evaluator.get("timeout_seconds"), "evaluator.timeout_seconds", 3600)
    repeats = _bounded(evaluator.get("repeats"), "evaluator.repeats", 5)

    gate = _object(values.get("gate"), "gate")
    gate_command = _command(gate.get("command"), "gate.command")
    if gate.get("required") is not True:
        raise SpecError("gate.required must be true")
    if values.get("direction") != "maximize":
        raise SpecError("direction must be maximize")

    budget = _object(values.get("budget"), "budget")
    if budget.keys() - _BUDGET_LIMITS.keys():
        raise SpecError("budget must use only candidates, wall_clock_minutes, max_model_calls or max_total_tokens")
    if not budget:
        raise SpecError("budget must set at least one of candidates, wall_clock_minutes, max_model_calls or max_total_tokens")
    for name, maximum in _BUDGET_LIMITS.items():
        if name in budget:
            _bounded(budget[name], f"budget.{name}", maximum)

    return Spec(repository, base_revision, program, {
        "image": image,
        "command": command,
        "unit": unit,
        "timeout_seconds": timeout,
        "repeats": repeats,
    }, {"command": gate_command, "required": True}, "maximize", budget)


def check_program(spec: Spec, checkout) -> None:
    """Require a single ordered pair of standalone marker lines in the program."""
    try:
        root = Path(checkout).resolve()
        path = (root / spec.program).resolve()
        inside_checkout = root in path.parents and path.is_file()
    except (OSError, ValueError, RuntimeError):
        raise SpecError("program must resolve to a file inside the checkout") from None
    if not inside_checkout:
        raise SpecError("program must resolve to a file inside the checkout")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        raise SpecError("program must be a readable UTF-8 file in the checkout") from None

    markers = {"EVOLVE-BLOCK-START": [], "EVOLVE-BLOCK-END": []}
    for number, line in enumerate(text.splitlines(), 1):
        marker = line.strip().removeprefix("#").strip()
        if marker in markers:
            markers[marker].append(number)
    for marker, lines in markers.items():
        if len(lines) != 1:
            raise SpecError(f"program must contain exactly one {marker} line (found {len(lines)})")
    if markers["EVOLVE-BLOCK-START"][0] > markers["EVOLVE-BLOCK-END"][0]:
        raise SpecError("program must have EVOLVE-BLOCK-START above EVOLVE-BLOCK-END")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", help="JSON spec to validate")
    parser.add_argument("--check-program", metavar="CHECKOUT", help="also validate program markers")
    args = parser.parse_args(argv)
    try:
        spec = load(args.path)
        if args.check_program is not None:
            check_program(spec, args.check_program)
    except SpecError as error:
        print(error, file=sys.stderr)
        return 2
    print(json.dumps(spec.as_dict()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
