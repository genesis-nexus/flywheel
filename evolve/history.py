"""Mine regression tasks from fixed trees, reverting only changed source."""
import ast
import difflib
import json
from pathlib import Path
import re
import subprocess

from .workspace import git, relative, revision, snapshot


def _tests(path):
    file = Path(path)
    return "tests" in file.parts or file.name.startswith("test_") or file.name.endswith("_test.py")


def _changed_tests(old, new):
    def methods(text):
        for cls in ast.parse(text).body:
            if isinstance(cls, ast.ClassDef):
                for method in cls.body:
                    if isinstance(method, ast.FunctionDef) and method.name.startswith("test"):
                        yield f"{cls.name}.{method.name}", ast.dump(method)
    before = dict(methods(old))
    return [name for name, body in methods(new) if before.get(name) != body]


def _introduction(repo, parent, path, old, new):
    from runner.pr_review import changed_lines

    left, right = old.splitlines(), new.splitlines()
    docs = set()
    for node in ast.walk(ast.parse(old)):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            docs.update(range(node.lineno-1, node.end_lineno))
    candidates = []
    for op, start, end, _, _ in difflib.SequenceMatcher(None, left, right, autojunk=False).get_opcodes():
        if op not in ("replace", "delete") or end - start > 12:
            continue
        for index in range(start, end):
            code = left[index].strip()
            if code and index not in docs and not code.startswith(("#", "import ", "from ", "class ", "@")):
                candidates.append(index)
    for index in sorted(candidates, key=lambda i: left[i].lstrip().startswith(("def ", "async def ")))[:6]:
        label = git(repo, "blame", "--porcelain", "-L", f"{index+1},{index+1}", parent, "--", path)
        origin, line, *_ = label.splitlines()[0].decode().split()
        try:
            patch = git(repo, "diff", "--no-ext-diff", "--no-textconv", origin+"^", origin, "--", path)
        except subprocess.CalledProcessError:
            continue
        if 0 < len(patch) <= 32000:
            files = [dict(filename=path, patch=patch.decode())]
            if (path, int(line)) in changed_lines(files):
                return dict(origin=origin, files=files, heuristic=True, bugs=[dict(file=path, line=int(line))])
    return None


def _case(repo, sha, execute, timeout):
    parent = revision(repo, sha+"^")
    changed = git(repo, "diff", "--name-only", "--no-renames", "-z", parent, sha, "--", "*.py")
    paths = changed.decode().strip("\0").split("\0")
    tests = [p for p in paths if _tests(p)]
    sources = [p for p in paths if not _tests(p)]
    if not tests or not 1 <= len(sources) <= 6:
        return
    buggy = {p: git(repo, "show", f"{parent}:{p}").decode() for p in sources}
    fixed = {p: git(repo, "show", f"{sha}:{p}").decode() for p in sources}
    if sum(len(v.encode()) for v in buggy.values()) > 240000:
        return
    summary = git(repo, "show", "-s", "--format=%s", sha).decode().strip()
    with snapshot(repo, sha) as root:
        for test in tests:
            if not relative(root, test).is_file():
                continue
            body = relative(root, test).read_text()
            try:
                before = git(repo, "show", f"{parent}:{test}").decode()
            except subprocess.CalledProcessError:
                before = ""
            names = _changed_tests(before, body) if "unittest.main(" in body else []
            cmd = ["python3", test, *names]
            for path, text in buggy.items():
                relative(root, path).write_text(text)
            bad = execute(root, cmd, timeout)
            if bad.returncode != 1 or not re.search(r"AssertionError|^FAIL: ", bad.stderr+bad.stdout, re.M):
                continue
            for path, text in fixed.items():
                relative(root, path).write_text(text)
            good = execute(root, cmd, timeout)
            if good.returncode != 0 or "Ran 0 tests" in good.stderr:
                continue
            if re.fullmatch(r"Flywheel reviewed change [\da-f-]+", summary):
                summary = "Fix the regression in " + ", ".join(sources) + ". " + " ".join(
                    name.split(".")[-1].replace("_", " ") for name in names)
            task = dict(id=sha[:12], revision=sha, parent=parent, summary=summary,
                        timestamp=int(git(repo, "show", "-s", "--format=%ct", sha)),
                        command=cmd, buggy_files=buggy, fixed_files=fixed, test_files={test: body})
            for path in sources:
                intro = _introduction(repo, parent, path, buggy[path], fixed[path])
                if intro:
                    task["review"] = intro
                    break
            return task


def partition(rows, fraction):
    """Keep later examples sealed. Drop earlier tasks overlapping their files."""
    rows = sorted(rows, key=lambda r: (r["timestamp"], r["id"]))
    n = max(1, round(len(rows) * fraction))
    sealed = rows[-n:]
    def paths(task):
        return set(task["fixed_files"]) | set(task["test_files"])
    blocked = set().union(*(paths(row) for row in sealed))
    train = [row for row in rows[:-n] if paths(row).isdisjoint(blocked)]
    return [dict(t, split="train") for t in train] + [dict(t, split="heldout") for t in sealed]


def mine(repo, execute, output, *, ref="HEAD", single=False, limit=60, scan=500, fraction=.25,
         timeout=30, paused=lambda: False):
    if not (1 <= limit <= 500 and 1 <= scan <= 10000 and 0 < fraction < 1 and 0 < timeout <= 3600):
        raise ValueError("Invalid mining limits")
    sha = revision(repo, ref)
    commits = [sha] if single else git(repo, "rev-list", "--no-merges", f"--max-count={scan}",
                                      sha, "--", "*.py").decode().splitlines()
    output = Path(output)
    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError(output)
    journal = output.with_suffix(".verified.jsonl")
    rows, reasons = [], {}
    for commit in commits:
        if paused():
            raise RuntimeError("Paused while mining")
        try:
            case = _case(repo, commit, execute, timeout)
        except (SyntaxError, UnicodeError, subprocess.SubprocessError, FileNotFoundError) as exc:
            reasons[commit] = type(exc).__name__
            continue
        if case:
            rows.append(case)
            with journal.open("a", encoding="utf-8") as stream:
                print(json.dumps(case, ensure_ascii=False), file=stream)
            print(f"Verified {len(rows)}: {case['id']} / {case['command'][1]}", flush=True)
            if len(partition(rows, fraction)) >= limit:
                break
    bank = partition(rows, fraction)
    if not bank:
        raise ValueError(f"No fail-before/pass-after tasks found in {len(commits)} commits")
    with output.open("x", encoding="utf-8") as stream:
        json.dump(bank, stream, ensure_ascii=False)
    return dict(base_revision=sha, verified=len(rows), train=sum(t["split"]=="train" for t in bank),
                heldout=sum(t["split"]=="heldout" for t in bank), dropped_overlap=len(rows)-len(bank),
                errors=reasons, image=getattr(execute, "image", None))
