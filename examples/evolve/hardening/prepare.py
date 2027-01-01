"""Prepare a tiny local replay of the Flywheel lesson-path fix. No model or network."""

import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[2]
sys.path.insert(0, str(SOURCE))
from evolve.workspace import git, revision


def prepare(out):
    fix = "345e44b6471bdbbf1f5a1b24946ba531e18fd06b"
    before = revision(SOURCE, fix + "^")
    module = "runner/lessons.py"

    def files(sha):
        return {module: git(SOURCE, "show", sha + ":" + module).decode("utf-8")}

    task = dict(id=fix, split="heldout", revision=fix, parent=before,
                fixed_files=files(fix), buggy_files=files(before))
    out.mkdir(parents=True)
    (out / "bank.json").write_text(json.dumps([task]) + "\n", encoding="utf-8")
    shutil.copyfile(HERE / "step.json", out / "step.json")
    root = out / "repo"
    (root / "runner").mkdir(parents=True)
    (root / module).write_text(task["fixed_files"][module], encoding="utf-8")
    shutil.copyfile(HERE / "test_lesson_paths.py", root / "test_lesson_paths.py")
    git(root, "init", "-q")
    git(root, "add", "--", module, "test_lesson_paths.py")
    git(root, "-c", "user.name=Flywheel fixture", "-c", "user.email=fixture@example.invalid",
        "-c", "core.hooksPath=/dev/null", "commit", "-qm", "Historical module plus narrow smoke test")
    print("Prepared", root, "at", revision(root, "HEAD"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="a new directory outside the checkout")
    try:
        prepare(parser.parse_args().output)
    except subprocess.CalledProcessError as error:
        sys.exit("Could not read the historical revision or create the fixture. Use a full release/2 clone. "
                 + error.stderr.decode(errors="replace"))
