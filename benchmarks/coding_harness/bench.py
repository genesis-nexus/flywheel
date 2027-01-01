"""Run the same coding tasks through several harnesses and tabulate the results.

    python -m benchmarks.coding_harness check-tasks
    python -m benchmarks.coding_harness build-verifier --engine docker
    python -m benchmarks.coding_harness run --config bench.json --out results/run1
    python -m benchmarks.coding_harness report results/run1

Each (task, harness, repeat) is one `coding_artifact` call, so it uses the production path: pinned
checkout, offline or model-network-only agent container with the 600 second stage cap, the 24,000
byte patch cap, and the independent check in the verifier image. Passing means `tests_passed`.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import uuid

HERE = Path(__file__).resolve().parent
TASKS = HERE / "tasks"
ROOT = HERE.parents[1]
GIT = ["git", "-c", "user.name=bench", "-c", "user.email=bench@example.invalid"]
DATE = {"GIT_AUTHOR_DATE": "2026-01-01T00:00:00+00:00", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00+00:00"}
CONFIG_KEYS = {"harnesses", "images", "verifier_image", "container_engine", "network", "model", "base_url",
               "key_env", "subscription", "pricing", "tasks", "repeats", "harness_timeout_seconds", "mini",
               "opencode"}
PRICE_KEYS = {"input_per_mtok", "output_per_mtok", "cached_input_per_mtok"}


def load_tasks(selected=None, root=TASKS):
    tasks = []
    for folder in sorted(p for p in Path(root).iterdir() if (p / "task.json").is_file()):
        task = json.loads((folder / "task.json").read_text(encoding="utf-8"))
        if task.get("id") != folder.name or not isinstance(task.get("instruction"), str):
            raise ValueError(f"Task {folder.name} needs an id equal to its folder name and an instruction")
        for part in ("repo", "check/run.sh"):
            if not (folder / part).exists():
                raise ValueError(f"Task {task['id']} is missing {part}")
        task["path"] = folder
        tasks.append(task)
    if selected:
        missing = set(selected) - {t["id"] for t in tasks}
        if missing:
            raise ValueError("Unknown task: " + ", ".join(sorted(missing)))
        tasks = [t for t in tasks if t["id"] in selected]
    return tasks


def materialize(task, parent):
    """Create the task's git checkout. The commit is deterministic for a given repo folder."""
    checkout = Path(parent) / task["id"]
    shutil.copytree(task["path"] / "repo", checkout)
    env = dict(os.environ, **DATE)
    run = lambda *a: subprocess.run([*GIT, "-C", str(checkout), *a], check=True, capture_output=True, env=env, text=True).stdout.strip()
    run("init", "-q")
    run("add", "-A")
    run("commit", "-q", "-m", "base")
    return checkout, run("rev-parse", "HEAD")


def check_tasks(selected=None):
    """Offline sanity check: the starter repo fails its check and the reference solution passes it."""
    problems = []
    for task in load_tasks(selected):
        script = task["path"] / "check" / "run.sh"
        outcomes = []
        for label, overlay in (("base", None), ("solution", task["path"] / "solution")):
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp) / "w"
                shutil.copytree(task["path"] / "repo", work)
                if overlay and overlay.is_dir():
                    shutil.copytree(overlay, work, dirs_exist_ok=True)
                done = subprocess.run(["sh", str(script)], cwd=work, capture_output=True, text=True, timeout=60)
                outcomes.append(done.returncode == 0)
        if outcomes != [False, True]:
            problems.append(f"{task['id']}: base passes={outcomes[0]}, solution passes={outcomes[1]} (want False, True)")
    return problems


def build_verifier(engine, tag):
    """Build the verifier image: python, git and every task's check under /opt/checks/<id>."""
    with tempfile.TemporaryDirectory() as tmp:
        for task in load_tasks():
            shutil.copytree(task["path"] / "check", Path(tmp) / "checks" / task["id"])
        shutil.copy(HERE / "verifier.Dockerfile", Path(tmp) / "Dockerfile")
        subprocess.run([engine, "build", "-t", tag, tmp], check=True)


def validate_config(config):
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        raise ValueError("Unknown config key: " + ", ".join(sorted(unknown)))
    from runner.harnesses import ACP_COMMANDS, NAMES
    harnesses = config.get("harnesses") or list(NAMES)
    allowed = set(NAMES) | {name + "@acp" for name in ACP_COMMANDS}
    if not harnesses or set(harnesses) - allowed or len(set(harnesses)) != len(harnesses):
        raise ValueError("harnesses must be distinct names from: " + ", ".join(NAMES)
                         + ", and name@acp to drive hermes, opencode, goose or pi over ACP")
    for key in ("model", "verifier_image"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise ValueError(f"Missing config field: {key}")
    if ("subscription" in config) == ("base_url" in config):
        raise ValueError("Set exactly one of subscription ({provider, owner}) or base_url")
    accounts = (config.get("subscription") or {}).get("accounts")
    if accounts is not None and not (isinstance(accounts, list) and accounts and len(set(accounts)) == len(accounts)
                                     and all(isinstance(a, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", a) for a in accounts)
                                     and config["subscription"].get("provider") == "chatgpt"):
        raise ValueError("subscription.accounts is a list of distinct short names and needs provider chatgpt")
    extra = set(config.get("subscription") or {}) - {"provider", "owner", "accounts", "cooldown_minutes", "max_wait_minutes"}
    if extra:
        raise ValueError("Unknown subscription key: " + ", ".join(sorted(extra)))
    for key in ("cooldown_minutes", "max_wait_minutes"):
        value = (config.get("subscription") or {}).get(key, 1)
        if type(value) not in (int, float) or value < 0:
            raise ValueError(f"subscription.{key} must be a number of minutes")
    pricing = config.get("pricing") or {}
    if set(pricing) - PRICE_KEYS or not all(isinstance(v, (int, float)) and v >= 0 for v in pricing.values()):
        raise ValueError("pricing takes non-negative " + ", ".join(sorted(PRICE_KEYS)))
    repeats = config.get("repeats", 1)
    if type(repeats) is not int or not 1 <= repeats <= 20:
        raise ValueError("repeats must be 1 to 20")
    return harnesses


def estimate_cost(meter, pricing):
    """API-list-price estimate from metered tokens. Same table for every harness. None without a table."""
    if not pricing or not {"input_per_mtok", "output_per_mtok"} <= set(pricing):
        return None
    if not meter:
        return None
    cached = min(meter["cached_tokens"], meter["prompt_tokens"])
    rate = pricing.get("cached_input_per_mtok", pricing["input_per_mtok"])
    return round(((meter["prompt_tokens"] - cached) * pricing["input_per_mtok"] + cached * rate
                  + meter["completion_tokens"] * pricing["output_per_mtok"]) / 1e6, 6)


def task_digest(task):
    """Digest of everything a task is made of: instruction, starter repo and independent check."""
    digest = hashlib.sha256()
    for part in ("task.json", "repo", "check"):
        root = task["path"] / part
        for path in sorted([root] if root.is_file() else root.rglob("*")):
            if path.is_file():
                digest.update(str(path.relative_to(task["path"])).encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def experiment_id(config, label, task):
    """What a measurement depends on. Rows recorded under another id must not be mixed into this run."""
    harness = label.partition("@")[0]
    images = config.get("images") or {}
    subscription = config.get("subscription") or {}
    identity = dict(
        model=config["model"], verifier_image=config["verifier_image"], engine=config.get("container_engine", "docker"),
        image=images.get(label, images.get(harness, f"flywheel-{harness}:local")), network=config.get("network"),
        base_url=config.get("base_url"), key_env=config.get("key_env"),
        subscription={k: subscription.get(k) for k in ("provider", "owner")} if subscription else None,
        pricing=config.get("pricing"), timeout=config.get("harness_timeout_seconds"),
        mini=config.get("mini") if harness == "mini-swe-agent" else None,
        opencode=config.get("opencode") if harness == "opencode" else None, task=task_digest(task))
    return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:16]


def build_profile(config, label, task, checkout, revision, account=None):
    """`label` is a harness name, or name@acp to drive the same harness over the Agent Client Protocol."""
    harness, _, driver = label.partition("@")
    images = config.get("images") or {}
    profile = dict(agent=harness, driver=driver or "native", repository="bench/" + task["id"], checkout=str(checkout), revision=revision,
                   hermes_image=images.get(label, images.get(harness, f"flywheel-{harness}:local")),
                   verifier_image=config["verifier_image"], network=config.get("network", "flywheel-model"),
                   model=config["model"], base_url=config.get("base_url", ""), check=f"/opt/checks/{task['id']}/run.sh",
                   repair_attempts=0,  # a cell measures one unaided attempt, as every earlier result did
                   metered=True, container_engine=config.get("container_engine", "docker"))
    for key in ("key_env", "harness_timeout_seconds", "mini", "opencode"):
        if key in config and (key not in ("mini", "opencode") or harness == key):
            profile[key] = config[key]
    if "subscription" in config:
        profile = {k: v for k, v in profile.items() if k not in ("network", "base_url", "key_env")}
        profile["subscription"] = {k: v for k, v in config["subscription"].items() if k in ("provider", "owner")}
        if account:
            profile["subscription"]["account"] = account  # validate_profile adds the offline network
    return profile


def run_one(config, harness, task, checkout, revision, repeat, run=None, account=None):
    from runner.hermes_coding import CodingError, coding_artifact, validate_profile
    profile = validate_profile(build_profile(config, harness, task, checkout, revision, account), Path("."))
    job = dict(lease_id=str(uuid.uuid4()), instruction=task["instruction"], brief="", feedback="", previous=None)
    metrics, error = {}, ""
    started = time.monotonic()
    try:
        (run or coding_artifact)(profile, job, metrics=metrics)
    except CodingError as exc:
        error = str(exc)
    wall = round(time.monotonic() - started, 3)
    # No meter means the agent stage never reported usage. That is unknown, not zero tokens and zero cost.
    meter = metrics.get("meter") or None
    used = meter or dict.fromkeys(("requests", "errors", "prompt_tokens", "completion_tokens", "cached_tokens", "model_seconds"))
    reported = metrics.get("reported") or {}
    # The benchmark measures the independent check, as this module README says. The production rubric
    # (scope, size, lessons) needs a brief with a file list, which a benchmark task does not have, so
    # scoring it here would fail every cell regardless of the patch. It is kept in the row, not folded
    # into the pass.
    # `tests_passed` is the runner's own verdict on the independent check: it already excludes a run the
    # harness stopped short of finishing (a time limit, an ACP stop reason, a mini-swe-agent limit), which
    # `patch_verified` on its own does not. Such a run keeps its checked patch and still never counts as a pass.
    rubric = metrics.get("rubric") or {}
    passed = bool(metrics.get("tests_passed")) and not error
    return dict(task=task["id"], harness=harness, repeat=repeat, model=config["model"],
                passed=passed, rubric_passed=rubric.get("passed"), patch_verified=bool(metrics.get("patch_verified")),
                timed_out=bool(metrics.get("timed_out")), error=error, wall_seconds=wall,
                agent_seconds=metrics.get("agent_seconds"), model_seconds=used["model_seconds"],
                requests=used["requests"], failed_requests=used["errors"], prompt_tokens=used["prompt_tokens"],
                completion_tokens=used["completion_tokens"], cached_tokens=used["cached_tokens"],
                tokens_metered=meter is not None, est_cost_usd=estimate_cost(meter, config.get("pricing")),
                reported_cost_usd=reported.get("cost_usd") if isinstance(reported.get("cost_usd"), (int, float)) else None,
                patch_bytes=metrics.get("patch_bytes"), acp=metrics.get("acp"), reported=reported,
                subscription=config["subscription"]["provider"] if "subscription" in config else None,
                account=account, statuses=(meter or {}).get("statuses") or {},
                finished=datetime.now(timezone.utc).isoformat(timespec="seconds"))


def summarize(rows):
    out = []
    for harness in dict.fromkeys(r["harness"] for r in rows):
        mine = [r for r in rows if r["harness"] == harness]
        passed = [r for r in mine if r["passed"]]
        costs = [r["est_cost_usd"] for r in mine if r["est_cost_usd"] is not None]
        metered = [r for r in mine if r["tokens_metered"]]
        total_cost = round(sum(costs), 6) if costs and len(costs) == len(mine) else None
        # Tokens per accepted change: every model token a harness spent divided by the patches the verifier
        # accepted. Only comparable when every run in the group was metered, so an unmetered run reports n/a.
        tokens = sum(r["prompt_tokens"] + r["completion_tokens"] for r in metered)
        tokens_per_pass = round(tokens / len(passed), 1) if passed and len(metered) == len(mine) else None
        # Runs a person would have had to pick up: the stage failed, ran out of time, or left no patch to
        # review. A patch the verifier rejected is a harness result, not an intervention, and is not counted.
        needs_human = sum(1 for r in mine if r["error"] or r["timed_out"] or not r.get("patch_bytes"))
        out.append(dict(
            harness=harness, runs=len(mine), passed=len(passed), pass_rate=round(len(passed) / len(mine), 3),
            patch_verified=sum(r["patch_verified"] for r in mine), errors=sum(bool(r["error"]) for r in mine),
            timed_out=sum(r["timed_out"] for r in mine),
            mean_wall_seconds=round(statistics.mean(r["wall_seconds"] for r in mine), 1),
            median_wall_seconds=round(statistics.median(r["wall_seconds"] for r in mine), 1),
            prompt_tokens=sum(r["prompt_tokens"] for r in metered), completion_tokens=sum(r["completion_tokens"] for r in metered),
            requests=sum(r["requests"] for r in metered), unmetered_runs=len(mine) - len(metered),
            est_cost_usd=total_cost,
            est_cost_per_pass_usd=round(total_cost / len(passed), 6) if total_cost is not None and passed else None,
            tokens_per_pass=tokens_per_pass, needs_human=needs_human))
    return out


def markdown(rows, config):
    summary = summarize(rows)
    fmt = lambda v, p="": "n/a" if v is None else f"{p}{v:,}" if isinstance(v, int) else f"{p}{v}"
    where = "ChatGPT subscription (" + config["subscription"]["provider"] + ")" if "subscription" in config else config.get("base_url")
    lines = ["# Coding harness comparison", "",
             f"Model: `{config['model']}` via {where}. Rows: {len(rows)}. Pass means the independent verifier accepted the "
             "submitted patch (`tests_passed`). Tokens are counted at the model endpoint the harness talks to, so they are "
             "comparable across harnesses. Cost is an estimate at the configured API list prices, not a bill; subscription runs "
             "spend plan allowance instead.", "",
             "| Harness | Passed | Pass rate | Needs human | Mean s | Median s | Prompt tok | Completion tok | Tokens per pass | Calls | Est. cost | Est. cost per pass |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['harness']} | {s['passed']}/{s['runs']} | {s['pass_rate']:.0%} | {s['needs_human']} | "
                     f"{s['mean_wall_seconds']} | {s['median_wall_seconds']} | {fmt(s['prompt_tokens'])} | "
                     f"{fmt(s['completion_tokens'])} | {fmt(s['tokens_per_pass'])} | {s['requests']} | "
                     f"{fmt(s['est_cost_usd'], '$')} | {fmt(s['est_cost_per_pass_usd'], '$')} |")
    unmetered = [s["harness"] for s in summary if s["unmetered_runs"]]
    if unmetered:
        lines += ["", "Runs with no token meter (the agent stage did not reach the guest): " + ", ".join(unmetered) + "."]
    harnesses = [s["harness"] for s in summary]
    lines += ["", "## Per task", "", "| Task | " + " | ".join(harnesses) + " |", "|---|" + "---|" * len(harnesses)]
    for task in dict.fromkeys(r["task"] for r in rows):
        cells = []
        for h in harnesses:
            mine = [r for r in rows if r["task"] == task and r["harness"] == h]
            cells.append(", ".join(("pass" if r["passed"] else "ERR" if r["error"] else "fail") + f" {r['wall_seconds']:.0f}s" for r in mine) or "-")
        lines.append(f"| {task} | " + " | ".join(cells) + " |")
    bad = [r for r in rows if r["error"]]
    if bad:
        lines += ["", "## Errors", ""] + [f"- {r['task']} / {r['harness']} #{r['repeat']}: {r['error']}" for r in bad]
    return "\n".join(lines) + "\n"


def write_report(out, rows, config):
    (out / "results.json").write_text(json.dumps(dict(config=config, summary=summarize(rows), runs=rows), indent=2) + "\n", encoding="utf-8")
    (out / "results.md").write_text(markdown(rows, config), encoding="utf-8")


class PoolExhausted(RuntimeError):
    pass


class AccountPool:
    """Spread runs over several ChatGPT accounts and rest an account that hits its plan limit.

    State lives in <out>/accounts.json so an interrupted run resumes with the same cooldowns. Every harness is
    spread evenly over the accounts (fewest uses by that harness first, then fewest overall). A 429 rests the account
    for `cooldown_minutes` (default 45); a 401 or 403 marks it as needing a new sign-in until someone clears it.
    """

    def __init__(self, sub, path, rows=(), clock=time.time, sleep=time.sleep):
        self.names = list(sub["accounts"])
        self.cooldown = float(sub.get("cooldown_minutes", 45)) * 60
        self.max_wait = float(sub.get("max_wait_minutes", 120)) * 60
        self.path, self.clock, self.sleep = Path(path), clock, sleep
        saved = json.loads(self.path.read_text()) if self.path.exists() else {}
        self.state = {n: {**dict(until=0, needs_login=False, reason=""), **saved.get(n, {})} for n in self.names}
        self.uses = {}
        for row in rows:
            if row.get("account") in self.names:
                key = (row["harness"], row["account"])
                self.uses[key] = self.uses.get(key, 0) + 1

    def save(self):
        self.path.write_text(json.dumps(self.state, indent=2) + "\n", encoding="utf-8")

    def available(self):
        now = self.clock()
        return [n for n in self.names if not self.state[n]["needs_login"] and self.state[n]["until"] <= now]

    def acquire(self, harness, skip=()):
        while True:
            free = [n for n in self.available() if n not in skip]
            if free:
                total = lambda n: sum(v for (h, a), v in self.uses.items() if a == n)
                name = min(free, key=lambda n: (self.uses.get((harness, n), 0), total(n), self.names.index(n)))
                self.uses[(harness, name)] = self.uses.get((harness, name), 0) + 1
                return name
            waiting = [self.state[n]["until"] for n in self.names if not self.state[n]["needs_login"] and n not in skip]
            if not waiting:
                raise PoolExhausted("No ChatGPT account is usable: " + ", ".join(
                    n + (" (needs sign-in)" if self.state[n]["needs_login"] else "") for n in self.names))
            delay = min(waiting) - self.clock()
            if delay > self.max_wait:
                raise PoolExhausted(f"Every account is resting for more than {self.max_wait / 60:.0f} minutes. Resume later.")
            print(f"All accounts are resting; waiting {max(delay, 1):.0f}s", flush=True)
            self.sleep(max(delay, 1))

    def report(self, name, row):
        """Update the account's state from a finished run. Returns True when the run should be retried elsewhere."""
        statuses = row.get("statuses") or {}
        if row.get("passed"):
            return False
        if statuses.get("429"):
            self.state[name].update(until=self.clock() + self.cooldown, reason="plan limit (429)")
        elif statuses.get("401") or statuses.get("403"):
            self.state[name].update(needs_login=True, reason="sign-in rejected (%s)" % ("401" if statuses.get("401") else "403"))
        else:
            return False
        self.save()
        return True


def run_cell(config, harness, task, checkout, revision, repeat, run, pool, out):
    """One benchmark cell. With an account pool, a run stopped by a plan limit or rejected sign-in is repeated on
    another account. The abandoned attempts go to attempts.jsonl, not into the results."""
    if pool is None:
        return run_one(config, harness, task, checkout, revision, repeat, run)
    tried, stopped = [], 0
    while True:
        account = pool.acquire(harness, skip=tried)
        row = run_one(config, harness, task, checkout, revision, repeat, run, account)
        tried.append(account)
        if not pool.report(account, row):
            row["accounts_tried"] = tried
            return row
        # A rate limit or rejected sign-in says nothing about the harness, so it is never scored as a failure.
        with (out / "attempts.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        stopped += 1
        if stopped >= 3 * len(pool.names):
            raise PoolExhausted("Accounts kept stopping this run (plan limit or sign-in). It is not recorded, so a resume retries it.")
        if len(tried) >= len(pool.names):
            tried = []  # every account has stopped once: wait for one to rest, or raise if none can
        print(f"{task['id']:12} {harness:15} #{repeat} account {account} stopped ({pool.state[account]['reason']}), trying another", flush=True)


def run_all(config, out, selected=None, resume=True, run=None):
    harnesses = validate_config(config)
    out.mkdir(parents=True, exist_ok=True)
    log = out / "runs.jsonl"
    if not resume:
        # A fresh run starts both logs empty, so a later resume never sees two runs mixed together.
        log.write_text("", encoding="utf-8")
        (out / "attempts.jsonl").unlink(missing_ok=True)
    rows = [json.loads(line) for line in log.read_text().splitlines() if line.strip()] if log.exists() else []
    sub = config.get("subscription") or {}
    pool = AccountPool(sub, out / "accounts.json", rows) if sub.get("accounts") else None
    tasks = load_tasks(selected or config.get("tasks"))
    wanted = {(t["id"], h): experiment_id(config, h, t) for t in tasks for h in harnesses}
    done = set()
    for r in rows:
        expected = wanted.get((r.get("task"), r.get("harness")))
        if expected is None:
            continue  # a cell this run does not cover
        if r.get("experiment") != expected:
            raise ValueError(f"{log} has a result for {r.get('task')} / {r.get('harness')} #{r.get('repeat')} recorded under a "
                             "different model, image, verifier, pricing or task. Use --no-resume or a new --out.")
        done.add((r["task"], r["harness"], r["repeat"]))
    with tempfile.TemporaryDirectory(prefix="flywheel-bench-") as tmp:
        for task in tasks:
            checkout, revision = materialize(task, tmp)
            for repeat in range(1, config.get("repeats", 1) + 1):
                for harness in harnesses:  # interleaved so plan limits and time of day hit every harness alike
                    if (task["id"], harness, repeat) in done:
                        continue
                    row = run_cell(config, harness, task, checkout, revision, repeat, run, pool, out)
                    row["experiment"] = wanted[(task["id"], harness)]
                    rows.append(row)
                    with log.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps(row) + "\n")
                    print(f"{task['id']:12} {harness:15} #{repeat} {'PASS' if row['passed'] else 'FAIL'} "
                          f"{row['wall_seconds']}s tokens {row['prompt_tokens']}/{row['completion_tokens']} {row['error']}", flush=True)
                    write_report(out, rows, config)
    write_report(out, rows, config)
    return rows


def main(argv=None):
    sys.path.insert(0, str(ROOT))
    parser = argparse.ArgumentParser(prog="python -m benchmarks.coding_harness", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check-tasks", help="verify every task offline: base fails, reference solution passes")
    bv = sub.add_parser("build-verifier", help="build the verifier image holding every task check")
    bv.add_argument("--engine", default="docker", choices=("docker", "podman"))
    bv.add_argument("--tag", default="flywheel-bench-verifier:local")
    r = sub.add_parser("run", help="run tasks across harnesses")
    r.add_argument("--config", type=Path, required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument("--task", action="append", help="limit to a task id (repeatable)")
    r.add_argument("--no-resume", action="store_true")
    r.add_argument("--dry-run", action="store_true")
    rep = sub.add_parser("report", help="rebuild results.md from a run directory")
    rep.add_argument("out", type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "check-tasks":
        problems = check_tasks()
        print("\n".join(problems) or "All tasks: base fails, solution passes")
        raise SystemExit(1 if problems else 0)
    if args.cmd == "build-verifier":
        return build_verifier(args.engine, args.tag)
    if args.cmd == "report":
        data = json.loads((args.out / "results.json").read_text())
        write_report(args.out, data["runs"], data["config"])
        print(args.out / "results.md")
        return
    config = json.loads(args.config.read_text(encoding="utf-8"))
    if args.dry_run:
        tasks = [t["id"] for t in load_tasks(args.task or config.get("tasks"))]
        print(json.dumps(dict(harnesses=validate_config(config), tasks=tasks, repeats=config.get("repeats", 1)), indent=2))
        return
    rows = run_all(config, args.out, args.task, not args.no_resume)
    print((args.out / "results.md").read_text())
    raise SystemExit(0 if rows else 1)
