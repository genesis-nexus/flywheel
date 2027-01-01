"""Verify a confirmed window patch on the pinned repo in a Python and Git image."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from evolve.workspace import Sandbox, git, snapshot

DIFFERENTIAL = """
import random
import sys
sys.path.insert(0, 'src')
from codecontext.generator import window
from original_window import window as reference

rng = random.Random(41187)
alphabets = ['abcdefghijklmnopqrstuvwxyz ', '0123456789 .-_/', 'abcXYZ!?', 'aßたİΣςſﬃµ\u0301🙂Z']
for i in range(5000):
    chars = rng.choice(alphabets)
    line = ''.join(rng.choices(chars, k=rng.randint(0, 450)))
    span = rng.choice([0, 1, 3, 180, len(line), len(line) + 1, rng.randint(0, 450)])
    terms = [''.join(rng.choices(chars, k=rng.randint(0, 6))) for _ in range(rng.randint(0, 10))]
    if i % 3 == 0:
        terms.extend([line[4:9], line[-2:]])
    expected = reference(line, iter(terms), span)
    actual = window(line, iter(terms), span)
    assert actual == expected, (line, terms, span, expected, actual)
print("5000 independent window comparisons passed")
"""


def verify(directory, image, engine):
    report = json.loads((directory / "report.json").read_text())
    if report["mode"] != "performance" or not report["passed"]:
        raise ValueError("Expected a confirmed performance result")
    execute = Sandbox(image, engine)
    program = "src/codecontext/generator.py"
    with snapshot(ROOT, report["base_revision"]) as root:
        # Extract the original function from the pinned file, without importing generated code.
        import ast
        source = (root / program).read_text()
        fn, = [n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == "window"]
        reference = ast.get_source_segment(source, fn)
        patch = (directory / "winner.patch").read_bytes()
        git(root, "apply", "--check", "-", data=patch)
        git(root, "apply", "-", data=patch)
        if sha256((root / program).read_bytes()).hexdigest() != report["winner"]["sha256"]:
            raise ValueError("Patch differs from confirmed winner")
        with (root / "original_window.py").open("x") as stream:
            stream.write(reference + "\n")
        for argv in (["python3", "tests/codecontext.py", "-v"], ["python3", "-c", DIFFERENTIAL]):
            result = execute(root, argv, 120)
            print(result.stdout, result.stderr)
            result.check_returncode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--image", required=True)
    parser.add_argument("--engine", choices=["docker", "podman"], default="docker")
    args = parser.parse_args()
    verify(args.directory, args.image, args.engine)
