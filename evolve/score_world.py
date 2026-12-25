"""Score a market-world policy program against the supplied world.

The world stays in this process: this file calls ``world.run``, holds every firm's books
and is the only place a decision is applied. A candidate's ``decide`` never runs here.
Each evaluation gets one child process, and only one JSON line per leadership meeting
crosses in each direction: a view out, a decision back. The child is given no output
path, no baseline vector and no file this process holds.

The search ranks on the mean paired cash gain over ``rules()`` across seeds 1 to 48, and
the confirmation pass scores seeds 49 to 144 and passes at 60 wins or more.
"""

import argparse
import importlib.util
import json
import math
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time

UNIT = "utf8_bytes"
SEARCH_SEEDS = tuple(range(1, 49))
CONFIRM_SEEDS = tuple(range(49, 145))
CONFIRM_WINS = 60
TIMEOUT_SECONDS = 60
TOLERANCE = 0.5
DEFAULT_TARGETS = Path("/opt/evolve/base/evolve/targets")

# Baseline cash, ``sum(f["cash"] for f in firms)`` at week 104 with ``world.rules``,
# measured on the supplied world (sha256 16443e45b726a4d96bf40fe33a2a437426a5debc7963262bd95fa1bc38f1e55e).
BASELINE = (
    2744.4052, 3753.7468, 3409.5643, 2029.6040, 2217.7132, 2926.1953, 2632.0560, 3330.6597,
    2599.6053, 2471.2510, 2578.8423, 1391.2107, 2879.7313, 3031.1862, 3426.6668, 2348.7003,
    1970.7240, 2625.1873, 1952.4353, 2569.7763, 2178.4527, 3334.3132, 2956.3632, 3573.5014,
    2655.4598, 1912.9169, 1854.1693, 1986.3230, 3607.6354, 1756.8228, 2003.7568, 2680.3980,
    2704.2092, 2460.5545, 2236.6266, 2806.9326, 2405.9870, 3446.8515, 1961.7832, 2795.4377,
    3280.9496, 2742.4696, 3336.2880, 3376.6629, 2203.5720, 2152.8478, 3451.0585, 3887.5406,
)

# The child reads one JSON line, answers with one, and checks on ``done`` that the policy
# did not rebind a name in its own copy of the world.
CHILD = r'''
import importlib.util
import json
import sys

sys.dont_write_bytecode = True  # never leave a __pycache__ beside the candidate
TARGETS, PROGRAM = sys.argv[1], sys.argv[2]
sys.path.insert(0, TARGETS)

import world


def snapshot():
    return {name: (id(value) if callable(value) else value) for name, value in vars(world).items()}


before = snapshot()
spec = importlib.util.spec_from_file_location("evolve_candidate", PROGRAM)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
decide = module.decide

for line in sys.stdin:
    message = json.loads(line)
    if "view" in message:
        print(json.dumps({"decision": decide(message["view"])}), flush=True)
    elif message.get("done"):
        after = snapshot()
        changed = sorted(name for name in set(before) | set(after) if before.get(name) != after.get(name))
        print(json.dumps({"mutated": changed}), flush=True)
        break
'''


class Failure(RuntimeError):
    """The candidate failed; the reason names the seed when there is one."""


class BaselineError(Failure):
    """The world itself changed, so nothing this run scores means anything."""


def _load(targets, name):
    path = Path(targets) / f"{name}.py"
    if not path.is_file():
        raise Failure(f"no {name}.py in {targets}")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _decision(value):
    """A decision is an object of finite numbers, with ``memo`` a string.

    Validated here, before ``world.apply`` sees it: the supplied world changes the firm
    and then raises, so a malformed decision applied there would corrupt this
    candidate's own books before it failed.
    """
    if not isinstance(value, dict):
        raise Failure("a decision must be an object")
    for key in ("hire_senior", "hire_junior", "price"):
        if key not in value:
            raise Failure(f"a decision needs {key}")
    for key, item in value.items():
        if key == "memo":
            if not isinstance(item, str):
                raise Failure("decision memo must be a string")
            continue
        if type(item) not in (int, float) or not math.isfinite(item):
            raise Failure(f"decision {key} must be a finite number")
    return value


class Sandbox:
    """One child process per evaluation, one view out and one decision back per meeting."""

    def __init__(self, program, targets, deadline):
        self.deadline = deadline
        self.scratch = tempfile.TemporaryDirectory(prefix="evolve-world-")
        env = {name: os.environ[name] for name in ("PATH", "HOME", "TMPDIR", "LANG") if name in os.environ}
        self.process = subprocess.Popen(
            [sys.executable, "-I", "-c", CHILD, str(targets), str(program)],
            cwd=self.scratch.name, env=env, text=True, bufsize=1, start_new_session=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.replies = queue.Queue()
        self.errors = []
        self.seed = None
        threading.Thread(target=self._pump, args=(self.process.stdout, self.replies, False), daemon=True).start()
        threading.Thread(target=self._pump, args=(self.process.stderr, self.errors, True), daemon=True).start()

    @staticmethod
    def _pump(stream, sink, keep):
        try:
            for line in stream:
                if keep:
                    sink.append(line.rstrip("\n"))
                else:
                    sink.put(line)
        except (OSError, ValueError):
            pass
        finally:
            if not keep:
                sink.put(None)

    def _remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise Failure(f"timed out{self._where()}")
        return left

    def _where(self):
        return f" on seed {self.seed}" if self.seed is not None else ""

    def _reason(self):
        return " ".join(self.errors[-3:]).strip()

    def _tail(self):
        reason = self._reason()
        return f": {reason}" if reason else ""

    def _reply(self):
        try:
            line = self.replies.get(timeout=self._remaining())
        except queue.Empty:
            self.kill()
            raise Failure(f"timed out{self._where()}") from None
        if line is None:
            self.process.wait(timeout=5)
            reason = self._reason()
            raise Failure(f"the candidate stopped{self._where()}" + (f": {reason}" if reason else ""))
        try:
            return json.loads(line)
        except ValueError as error:
            raise Failure(f"the candidate answered unusable JSON{self._where()}: {error}") from None

    def decide(self, view):
        self._remaining()
        try:
            self.process.stdin.write(json.dumps({"view": view}) + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, ValueError):
            raise Failure(f"the candidate stopped{self._where()}" + self._tail()) from None
        message = self._reply()
        if not isinstance(message, dict) or "decision" not in message:
            raise Failure(f"the candidate answered {message!r}{self._where()}")
        return _decision(message["decision"])

    def finish(self):
        try:
            self.process.stdin.write(json.dumps({"done": True}) + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, ValueError):
            raise Failure(f"the candidate stopped{self._where()}" + self._tail()) from None
        message = self._reply()
        changed = message.get("mutated") if isinstance(message, dict) else None
        if changed:
            raise Failure(f"the candidate rebound world.{', world.'.join(changed)} in its own process")
        if changed is None:
            raise Failure(f"the candidate answered {message!r} when asked to finish")

    def kill(self):
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def close(self):
        try:
            if self.process.poll() is None:
                self.kill()
        finally:
            for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass
            self.scratch.cleanup()


def _cash(world, seed, decide):
    return sum(firm["cash"] for firm in world.run(seed, decide=decide)["firms"])


def _baseline(world, seeds):
    return tuple(_cash(world, seed, world.rules) for seed in seeds)


def _check_baseline(world):
    """Recompute the baseline here, compare it with the recorded one, and return it.

    The recorded vector is the guard against a world that changed; the ranking uses this
    measurement, so the seed program's gains are exactly zero rather than zero to the
    precision the vector was written at.
    """
    measured = _baseline(world, SEARCH_SEEDS)
    for index, (got, want) in enumerate(zip(measured, BASELINE)):
        if abs(got - want) > TOLERANCE:
            raise BaselineError(
                "the world changed outside the candidate's region: "
                f"seed {index + 1} is {got:.1f}, the recorded baseline is {want:.1f}"
            )
    return measured


def _run(world, program, targets, seeds, timeout, repeat):
    sandbox = Sandbox(program, targets, time.monotonic() + timeout)
    try:
        passes = []
        for _ in range(repeat):
            pass_ = []
            for seed in seeds:
                sandbox.seed = seed
                try:
                    pass_.append(_cash(world, seed, sandbox.decide))
                except Failure as error:
                    raise Failure(str(error) if "seed" in str(error) else f"{error} on seed {seed}") from None
            passes.append(pass_)
        sandbox.seed = None
        sandbox.finish()
    finally:
        sandbox.close()
    if any(pass_ != passes[0] for pass_ in passes[1:]):
        raise Failure("the seed list did not repeat exactly")
    return passes[0]


def _rows(seeds, values):
    return [{"id": f"seed-{seed}", "found": round(value), "tokens": 0} for seed, value in zip(seeds, values)]


def _search(world, program, targets, timeout, baseline):
    cash = _run(world, program, targets, SEARCH_SEEDS, timeout, 2)
    gains = [got - want for got, want in zip(cash, baseline)]
    combined = sum(gains) / len(gains)
    return {"unit": UNIT, "combined_score": combined, "cases": _rows(SEARCH_SEEDS, cash)}


def _confirm(world, program, targets, timeout):
    cash = _run(world, program, targets, CONFIRM_SEEDS, timeout, 1)
    baseline = _baseline(world, CONFIRM_SEEDS)
    wins = sum(1 for got, want in zip(cash, baseline) if got > want)
    return {
        "unit": UNIT,
        "combined_score": wins,
        "passed": wins >= CONFIRM_WINS,
        # No seed row exists for these cases, so record the gain rather than the cash.
        "cases": _rows(CONFIRM_SEEDS, [got - want for got, want in zip(cash, baseline)]),
    }


def _publish(out, payload):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out) as staging:
        staged = Path(staging) / "score.json"
        staged.write_text(json.dumps(payload, allow_nan=False) + "\n", encoding="utf-8")
        staged.replace(out / "score.json")


def main(argv=None, *, timeout=TIMEOUT_SECONDS, targets=DEFAULT_TARGETS):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--program", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--confirm", action="store_true")
    args = parser.parse_args(argv)
    target = args.out / "score.json"
    try:
        target.unlink(missing_ok=True)
        if not args.program.is_file():
            raise Failure(f"no program at {args.program}")
        targets = Path(targets).resolve()
        world = _load(targets, "world")
        baseline = _check_baseline(world)
        if args.confirm:
            payload = _confirm(world, args.program, targets, timeout)
        else:
            payload = _search(world, args.program, targets, timeout, baseline)
        _publish(args.out, payload)
    except Failure as error:
        print(f"evolve score_world: {error}", file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        print(f"evolve score_world: {error}", file=sys.stderr)
        return 2
    if args.confirm:
        print(f"confirmation: {payload['combined_score']} of {len(CONFIRM_SEEDS)} wins, "
              + ("pass" if payload["passed"] else "fail"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
