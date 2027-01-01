"""A metered source-editing arm with hidden checks in an independent container."""
import ast
from contextlib import contextmanager
from pathlib import Path
import subprocess
import tempfile

from .workspace import relative, snapshot


@contextmanager
def _tree(ctx, task):
    if task.get("toy"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            for name, text in task["test_files"].items():
                relative(root, name).write_text(text)
            yield root
    else:
        with snapshot(ctx.repo, task["revision"]) as root:
            for key in ("test_files", "fixed_files"):
                for path, text in task[key].items():
                    if relative(root, path).read_text() != text:
                        raise ValueError("Historical file differs from the pinned task")
            yield root


def _edits(files, edits):
    if not isinstance(edits, list) or not 1 <= len(edits) <= 20:
        raise ValueError("Expected 1–20 exact replacements")
    updated, size = files.copy(), 0
    for edit in edits:
        if not isinstance(edit, dict):
            raise ValueError("Expected an edit object")
        file, before, after = (edit.get(k) for k in ("file", "before", "after"))
        if (not all(isinstance(v, str) for v in (file, before, after)) or file not in files
                or not before or updated[file].count(before) != 1):
            raise ValueError("Expected a unique match in an allowed source file")
        size += len(before.encode()) + len(after.encode())
        if size >= 24000:
            raise ValueError("Edits too large")
        updated[file] = updated[file].replace(before, after, 1)
    if files == updated:
        raise ValueError("No change")
    for path, body in updated.items():
        # Refuse new process exits or attempts to inspect the hidden verifier.
        def sensitive(source):
            return [ast.dump(n) for n in ast.walk(ast.parse(source)) if
                    (isinstance(n, ast.Name) and n.id in {"exit", "quit", "SystemExit", "exec", "eval",
                                                         "__import__", "globals", "locals", "__builtins__"})
                    or (isinstance(n, ast.Attribute) and n.attr in {"_exit", "exit", "_getframe", "modules",
                                                                   "settrace", "currentframe", "stack"})]
        if sensitive(body) != sensitive(files[path]):
            raise ValueError("Process or verifier inspection changed")
    return updated


def rollout(ctx, task, prefix):
    """The agent receives buggy source only. Tests and reference edits stay with the verifier."""
    before = ctx.usage["tokens"]
    response = ctx.model("repair", dict(
        instruction='Fix the described behavior. Reply with {"edits":[{"file":"path","before":"unique '
                    'original snippet","after":"replacement"}]}. Use literal exact snippets. '
                    'Only change the supplied source. Never inspect tests or alter the verifier.',
        guidance=prefix, task=task["summary"], files=task["buggy_files"]))
    tokens = ctx.usage["tokens"] - before
    return dict(verify_edits(ctx, task, response.get("edits")), tokens=tokens)


def verify_edits(ctx, task, edits):
    """Replay an arm independently from inference, without attributing model usage."""
    try:
        updated = _edits(task["buggy_files"], edits)
    except (ValueError, SyntaxError, RecursionError) as exc:
        return dict(passed=False, trace=f"Rejected edits: {exc}")
    with _tree(ctx, task) as root:
        for path, text in updated.items():
            relative(root, path).write_text(text)
        try:
            result = ctx.execute(root, task["command"], 60)
        except subprocess.TimeoutExpired:
            return dict(passed=False, trace="Verification timed out")
    passed = result.returncode == 0 and "Ran 0 tests" not in result.stderr
    detail = "verified" if passed else (result.stderr or result.stdout)[-800:]
    return dict(passed=passed, trace=dict(task=task["summary"][:300], result=detail))
