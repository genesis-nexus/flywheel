"""Run the offline code-context comparison, or score a previous run.

    python -m benchmarks.code_context run --out /tmp/cc
    python -m benchmarks.code_context run --out /tmp/cc --cgr-python /path/to/venv/bin/python
    python -m benchmarks.code_context report /tmp/cc
"""
import argparse
import json
from pathlib import Path
import sys

from codecontext import counter as token_counter, tokens as package_tokens

from . import cgr, evaluate


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--cgr-python", default=cgr.interpreter(),
                     help="interpreter holding code-graph-rag==0.7.294 (env FLYWHEEL_CGR_PYTHON)")
    run.add_argument("--tokenizer-cache", type=Path, default=Path.home() / ".cache/codecontext-tokenizer")
    run.add_argument("--bytes", action="store_true", help="count UTF-8 bytes instead of model tokens")
    run.add_argument("--repository", type=Path, default=None)
    run.add_argument("--keep", action="store_true", help="keep the temporary corpus directory")
    run.add_argument("--budget-scale", type=float, default=1.0,
                     help="multiply every case budget, e.g. 0.5 for 300 tokens or 2 for 1200")
    commands.add_parser("report").add_argument("directory", type=Path)
    args = parser.parse_args(argv)
    if args.command == "report":
        payload = json.loads((args.directory / "results.json").read_text(encoding="utf-8"))
        print(json.dumps(payload["summary"], indent=2, sort_keys=True))
        return 0
    count, unit = (None, "utf8_bytes") if args.bytes else token_counter(args.tokenizer_cache)
    if args.cgr_python:
        ready, detail = cgr.available(args.cgr_python)
        if not ready:
            print(f"CGR arm will not run: {detail}", file=sys.stderr)
            args.cgr_python = None
    result = evaluate.run(args.out, cgr_python=args.cgr_python, count_tokens=count, unit=unit,
                          repository=args.repository, keep=args.keep, budget_scale=args.budget_scale)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
