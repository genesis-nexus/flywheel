"""Build a historical review excerpt and two behavior-preserving controls."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from evolve.workspace import git

ORIGIN = "662e29ce1b8daa2c50b4ed8b253ecaa69828fbe7"
FIX = "345e44b6471bdbbf1f5a1b24946ba531e18fd06b"


def controls():
    path = "runner/lessons.py"
    source = git(ROOT, "show", f"{ORIGIN}:{path}").decode().splitlines()
    origin = git(ROOT, "blame", "--porcelain", "-L", "180,180", FIX+"^", "--", path)
    if origin.split()[:2] != [ORIGIN.encode(), b"166"]:
        raise ValueError("Unexpected regression origin")
    hunk = "@@ -0,0 +158,13 @@\n" + "\n".join("+"+s for s in source[157:170])
    yield dict(id=FIX, origin=ORIGIN, split="heldout", kind="historical",
               files=[dict(filename=path, patch=hunk)], bugs=[dict(file=path, line=165, end=166)])
    for split, patch in (
        ("train", '@@ -95,2 +95,2 @@\n-    name = raw.strip("._-")\n+    name = raw.strip("-_.")\n     return name or "task"'),
        ("heldout", '@@ -95,2 +95,2 @@\n     name = raw.strip("._-")\n-    return name or "task"\n+    return name if name else "task"'),
    ):
        yield dict(id=split+"-control", split=split, kind="clean", files=[dict(filename=path, patch=patch)], bugs=[])


if __name__ == "__main__":
    with Path(sys.argv[1]).open("x") as output:
        json.dump(list(controls()), output, indent=2)
