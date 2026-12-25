"""Prepare a logged winner for human review using the self-build checks."""

from dataclasses import dataclass, replace
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tempfile
from uuid import uuid4

from benchmarks.code_context.cases import by_id as benchmark_case
from runner.checks import rubric
from runner.hermes_coding import VERIFY, VERIFY_PATCH

from .engine import blocks_of, splice
from .evaluator import EvaluationError, evaluate
from .log import Job
from .run import _in_image
from .spec import Spec


_OUTPUT_LIMIT = 2000
# 15 runs of the unchanged generator on 23 December scored 33, 34 or 35 of 48.
_NOISE_FLOOR = 2
# The 23 December winner traded depth for breadth by losing on four- and five-label cases;
# only cases with several labels have room to give up a location.
_DEPTH_LABELS = 3
# That winner lost one location per affected case; allow one, not a deeper cut.
_DEPTH_LOSS_LIMIT = 1


@dataclass(frozen=True)
class HandOff:
    ok: bool
    reason: str | None
    patch_path: Path | None
    verify_path: Path
    scores_path: Path
    verifier_exit: int | None
    first_line: str


class _Refused(ValueError):
    pass


def _git(repo, *args, env, stdout=subprocess.PIPE, **kwargs):
    return subprocess.run(["git", "-C", str(repo), *args], env=env, stdout=stdout,
                          check=True, timeout=60, **kwargs).stdout


def _program_bytes(seed, row):
    try:
        text = splice(seed.decode("utf-8"), blocks_of(row["block_after"])).encode("utf-8")
    except ValueError as exc:
        raise _Refused(f"Could not rebuild winner row {row['ordinal']}: {exc}") from exc
    if sha256(text).hexdigest() != row["patch_hash"]:
        raise _Refused(f"Winner row {row['ordinal']} rebuild does not match its patch_hash.")
    return text


def _reconstruct_patch(spec, base, row, root, pack):
    # Pin both source and destination independently of the caller's Git environment.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ATTR_NOSYSTEM="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
    tree_ref = f"{spec.base_revision}^{{tree}}"
    tree = _git(base, "rev-parse", "--verify", "--end-of-options", tree_ref, env=env).strip().decode("ascii")
    with pack.open("wb") as stream:
        _git(base, "pack-objects", "--revs", "--stdout", env=env,
             input=(tree_ref + "\n").encode(), stdout=stream)

    work = root / "tree"
    work.mkdir()
    _git(work, "init", "-q", "--object-format=sha1", "--template=", env=env)
    with pack.open("rb") as stream:
        _git(work, "index-pack", "--stdin", env=env, stdin=stream, stdout=subprocess.DEVNULL)
    # The pack contains tree objects and blobs, not the base commit itself.
    _git(work, "read-tree", "--reset", "-u", tree, env=env)
    relative = Path(spec.program)
    target = work / relative
    if (relative.is_absolute() or ".." in relative.parts or ".git" in relative.parts
            or target.resolve() != target or not target.is_file()):
        raise _Refused("The program must be a regular file in the pinned tree.")
    index_path = f":{relative.as_posix()}"
    seed = _git(work, "show", index_path, env=env)
    text = _program_bytes(seed, row)
    target.write_bytes(text)
    _git(work, "add", "-A", env=env)
    if _git(work, "show", index_path, env=env) != text:
        raise _Refused("Git staging changed the exact scored program.")
    patch = _git(work, "diff", "--cached", "--binary", "--full-index", "--no-renames",
                 "--no-ext-diff", "--no-textconv", tree, "--", env=env)
    return tree, patch


def _brief(spec):
    # The rubric's backtick-delimited path must remain a single literal entry.
    fields = (spec.repository, spec.base_revision, spec.program)
    if "`" in spec.program or any(value.splitlines() != [value] for value in fields):
        raise _Refused("The spec cannot be represented as a single-file brief.")
    return (f"Repository: {spec.repository}\nBase revision: {spec.base_revision}\n"
            f"Program: {spec.program}\n\n## Files in scope\n\n- `{spec.program}`\n")


def _run_container(command, **kwargs):
    return subprocess.run(command, stdin=subprocess.DEVNULL, check=False, **kwargs)


def _verify(tree, profile, inputs):
    checking_patch = profile.get("verification") == "patch"
    if not checking_patch and "check" not in profile:
        raise _Refused("A profile whose verification is not 'patch' must define 'check'.")
    args = ["-c", VERIFY_PATCH, "verify", tree] if checking_patch else ["-c", VERIFY, "verify", tree, profile["check"]]
    check_name = "Independent patch check" if checking_patch else "Independent check"
    engine, image = profile.get("container_engine", "docker"), profile["verifier_image"]
    quiet = dict(timeout=20, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        inspected = _run_container([engine, "image", "inspect", image], **quiet)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, b"", f"Could not inspect verifier image {image!r}: {exc}", None
    if inspected.returncode:
        return None, b"", f"Verifier image {image!r} is not available locally.", None

    name = f"flywheel-winner-{uuid4().hex}"
    command = [engine, "run", "--rm", "--name", name, "--network", "none", "--read-only",
               "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=128",
               "--memory=1g", "--cpus=2", "--tmpfs", "/tmp:rw,size=512m,mode=1777",
               "--user", "65532:65532", "--env", "HOME=/tmp", "--log-driver=none",
               "--pull=never", "--volume", f"{inputs}:/inputs:ro", "--entrypoint", "sh",
               image, *args]
    with tempfile.TemporaryFile() as output:
        status = None
        try:
            status = _run_container(command, timeout=180, stdout=output,
                                    stderr=subprocess.STDOUT).returncode
            reason = f"Verifier exited with status {status}" if status else None
        except subprocess.TimeoutExpired:
            reason = "Verifier timed out"
            try:
                _run_container([engine, "rm", "-f", name], **quiet)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError as exc:
            reason = f"Could not start verifier: {exc}"
        output.seek(0)
        head = output.read(_OUTPUT_LIMIT)
        if reason:
            size = output.seek(0, os.SEEK_END)
            output.seek(max(0, size - _OUTPUT_LIMIT))
            tail = output.read(_OUTPUT_LIMIT).decode("utf-8", "replace").strip()
            if tail:
                reason += f": {tail}"
        return status, head, reason, check_name


def _confirm(spec, program, profile, scores):
    """Score the exact winning program once with the spec's confirmation command."""
    confirming = replace(spec, evaluator=replace(spec.evaluator, command=spec.confirm.command, repeats=1))
    try:
        runner = _in_image(spec.evaluator.image, profile.get("container_engine", "docker"))
        with tempfile.TemporaryDirectory(prefix="evolve-confirm-") as workdir:
            result = evaluate(confirming, program, workdir=workdir, runner=runner)
    except (EvaluationError, OSError, ValueError) as exc:
        raise _Refused(f"Could not confirm the winner: {exc}") from exc
    scores["confirmation"] = {"score": result.combined_score, "minimum": spec.confirm.minimum, "cases": result.cases}
    if result.combined_score < spec.confirm.minimum:
        raise _Refused(f"Confirmation scored {result.combined_score:g}; the spec needs {spec.confirm.minimum}.")


def _compare_with_seed(row, scores, confirm=None):
    seed = next((candidate for candidate in scores["candidates"] if candidate["ordinal"] == 1), None)
    if seed is None:
        raise _Refused("No seed row (ordinal 1) to compare with the winner.")

    before = {case["id"]: case["found"] for case in json.loads(seed["cases_json"])}
    after = {case["id"]: case["found"] for case in json.loads(row["cases_json"])}
    # Keep evidence for every case, even when one of them makes the rows incomparable.
    scores["case_deltas"] = deltas = {}
    for case_id in sorted(before.keys() | after.keys()):
        seed_found, winner_found = before.get(case_id), after.get(case_id)
        delta = None if seed_found is None or winner_found is None else winner_found - seed_found
        deltas[case_id] = {"before": seed_found, "after": winner_found, "delta": delta}
    if missing := sorted(before.keys() ^ after.keys()):
        ids = ", ".join(repr(case_id) for case_id in missing)
        raise _Refused(f"Seed and winner scores are not comparable: different case IDs ({ids}).")

    if confirm is not None:
        # The spec's own confirmation replaces the code-context label and margin rules.
        if seed["score"] is None or row["score"] <= seed["score"]:
            raise _Refused("The winner does not score above the seed.")
        return

    for case_id, evidence in deltas.items():
        delta = evidence["delta"]
        if delta >= 0:
            continue
        # Case rows record locations found, not the fixture's total label count.
        try:
            labels = len(benchmark_case(case_id).labels)
        except KeyError:
            raise _Refused(f"Case {case_id!r} has unknown label count (delta {delta:+d}).") from None
        allowed_loss = _DEPTH_LOSS_LIMIT if labels >= _DEPTH_LABELS else 0
        if delta < -allowed_loss:
            raise _Refused(f"Case {case_id!r} ({labels} labels) has delta {delta:+d}; "
                           f"allowed loss is {allowed_loss}.")

    if seed["score"] is None:
        raise _Refused("Seed row (ordinal 1) has no score to compare with the winner.")
    margin = row["score"] - seed["score"]
    if margin <= _NOISE_FLOOR:
        raise _Refused(f"Winner score margin {margin:+g} must exceed the noise floor of {_NOISE_FLOOR}.")


def hand_off(spec: Spec, *, base, job: Job, profile, out_dir) -> HandOff:
    """Export a finished job's best accepted patch and independent check evidence."""
    # Job exposes the candidates but has no job-row accessor in this checkout.
    job_row = dict(job._db.execute("SELECT * FROM evolve_jobs WHERE id = ?", (job.id,)).fetchone())
    scores = {"job": job_row, "candidates": job.rows()}
    row = job.best()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    patch_path = None
    verify_path = out_dir / "verify.txt"
    scores_path = out_dir / "scores.json"
    status, output, check_name = None, b"", None
    try:
        if row is None:
            raise _Refused("No accepted winner to hand off.")
        if any(job_row[field] != getattr(spec, field) for field in ("repository", "base_revision", "program")):
            raise _Refused("The supplied spec does not match the logged repository, revision and program.")
        _compare_with_seed(row, scores, spec.confirm)
        brief = _brief(spec)
        with tempfile.TemporaryDirectory(prefix="evolve-winner-") as temporary:
            root = Path(temporary).resolve()
            inputs = root / "inputs"
            inputs.mkdir()
            pack = inputs / "base.pack"
            tree, patch = _reconstruct_patch(spec, base, row, root, pack)
            if len(patch) >= rubric.PATCH_LIMIT:
                raise _Refused(f"Patch is {len(patch):,} bytes; limit is under {rubric.PATCH_LIMIT:,} bytes.")
            if not patch:
                raise _Refused("The winning program is unchanged from the pinned base.")
            if spec.confirm is not None:
                _confirm(spec, root / "tree" / spec.program, profile, scores)
            patch_path = out_dir / "winner.patch"
            patch_path.write_bytes(patch)
            (inputs / "candidate.patch").write_bytes(patch)
            (inputs / "issue.md").write_text(brief, encoding="utf-8")
            for path in inputs.iterdir():
                path.chmod(0o444)
            inputs.chmod(0o555)
            try:
                status, output, reason, check_name = _verify(tree, profile, inputs)
            finally:
                inputs.chmod(0o755)
        scores["rubric"] = result = rubric.score(patch, brief)
        if not result["passed"]:
            failure = "; ".join(item["reason"] for item in result["items"] if not item["passed"])
            reason = f"{failure} {reason}" if status is None and reason else failure
    except _Refused as exc:
        reason = str(exc)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        reason = f"Could not reconstruct the winner patch: {exc}"
    heading = f"{check_name}\n".encode("utf-8") if check_name else b""
    verify_path.write_bytes(heading + output)
    scores.update(verifier_exit=status, reason=reason)
    scores_path.write_text(json.dumps(scores, indent=2) + "\n", encoding="utf-8")
    lines = output.decode("utf-8", "replace").splitlines()
    return HandOff(reason is None, reason, patch_path, verify_path, scores_path,
                   status, lines[0] if lines else "")
