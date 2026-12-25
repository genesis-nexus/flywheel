"""Score one code-context suite run against the checkout baked into the image."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


BASE = Path("/opt/evolve/base")
VOCAB = Path("/opt/evolve/vocab")
PROGRAM = Path("src/codecontext/generator.py")
UNIT = "o200k_base_tokens"


def _count(value):
    if type(value) is not int or value < 0:
        raise ValueError("found and token counts must be nonnegative integers")
    return value


def _score(data):
    if not isinstance(data, dict) or data.get("unit") != UNIT:
        unit = data.get("unit") if isinstance(data, dict) else None
        raise ValueError(f"results.json unit {unit!r} does not match {UNIT!r}")
    try:
        cases = data["cases"]
        if not isinstance(cases, list) or not cases:
            raise ValueError("cases must be a nonempty list")
        rows = []
        for case in cases:
            case_id = case["id"]
            if not isinstance(case_id, str):
                raise ValueError("case id must be a string")
            arm = case["arms"]["combined"]
            if not isinstance(arm, dict):
                raise ValueError(f"case {case_id}: combined arm must be an object")
            # Failed arms are excluded from the suite summary.
            status = arm.get("status", "ok")
            if status not in ("ok", "disabled"):
                raise ValueError(f"case {case_id}: combined arm status {status!r}")
            rows.append({"id": case_id, "found": _count(arm["found"]), "tokens": _count(arm["tokens"])})
        summary = data["summary"]["arms"]["combined"]
        combined = _count(summary["found"]) - _count(summary["total_tokens"]) / 1e6
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError(f"unusable results.json: {error}") from error
    return {"unit": UNIT, "combined_score": combined, "cases": rows}


def main(argv=None, *, runner=subprocess.run):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget-scale", type=float, required=True)
    parser.add_argument("--program", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    target = args.out / "score.json"

    try:
        target.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(prefix="evolve-score-") as temporary:
            scratch = Path(temporary)
            tree = scratch / "tree"
            suite_out = scratch / "suite"
            shutil.copytree(BASE, tree, symlinks=True)
            shutil.copyfile(args.program, tree / PROGRAM)
            result = runner(
                ["python3", "-m", "benchmarks.code_context", "run", "--out", str(suite_out),
                 "--tokenizer-cache", str(VOCAB), "--budget-scale", str(args.budget_scale)],
                cwd=tree, env={**os.environ, "PYTHONPATH": str(tree / "src")},
            )
            if result.returncode:
                raise ValueError(f"code-context suite exited with status {result.returncode}")
            results = suite_out / "results.json"
            if not results.is_file():
                raise ValueError("code-context suite did not write results.json")
            try:
                data = json.loads(results.read_text(encoding="utf-8"))
            except (ValueError, RecursionError) as error:
                raise ValueError(f"unusable results.json: {error}") from error
            payload = json.dumps(_score(data), allow_nan=False) + "\n"
        args.out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=args.out) as staging:
            # Publish only a complete score, without leaving a partial score.json.
            staged = Path(staging) / target.name
            staged.write_text(payload, encoding="utf-8")
            staged.replace(target)
    except (OSError, ValueError) as error:
        print(f"evolve score: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
