"""Check references on added Markdown lines, or fetch a host-side title map."""

import argparse
import json
import os
from pathlib import Path
import re
import sys

HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
MENTION = re.compile(r"\b(?:PR|issue)[ \t]+#([0-9]+)\b", re.IGNORECASE)
TARGET = re.compile(r"/(?:pull|issues)/([0-9]+)(?![\w%-])")
LINK = re.compile(r'''\[([^\]]*)\]\([ \t]*<?([^\s>)]+)>?(?:[ \t]+(?:"[^"]*"|'[^']*'))?[ \t]*\)''')
LABEL = re.compile(r"#([0-9]+)\b")
DEFAULT_REPOSITORY = "genesis-nexus/flywheel"


def _destination(header):
    path = header.split("\t", 1)[0]
    if path.startswith('"') and path.endswith('"'):
        # Git quotes paths with C-style escapes, including octal UTF-8 bytes.
        escapes = {b"t": b"\t", b"n": b"\n", b"r": b"\r", b"b": b"\b",
                   b"a": b"\a", b"f": b"\f", b"v": b"\v"}

        def unescape(match):
            value = match[1]
            return bytes([int(value, 8)]) if len(value) == 3 else escapes.get(value, value)

        path = re.sub(rb"\\([0-3][0-7]{2}|.)", unescape, path[1:-1].encode("utf-8"))
        path = path.decode("utf-8", errors="replace")
    return path.removeprefix("b/")


def _markdown_additions(patch):
    path = ""
    # Count both sides so an added line beginning with `++ ` is not a file header.
    old = new = 0
    for line in patch.split("\n"):
        line = line.removesuffix("\r")
        if old or new:
            if line.startswith("+"):
                new -= 1
                if path.endswith(".md"):
                    yield path, line[1:]
            elif line.startswith("-"):
                old -= 1
            elif line.startswith(" "):
                old -= 1
                new -= 1
        elif line.startswith("diff --git "):
            path = ""
        elif line.startswith("+++ "):
            path = _destination(line[4:])
        elif match := HUNK.match(line):
            old, new = (int(count) if count is not None else 1 for count in match.groups())


def check_refs(patch, refs=None):
    """Return (rows, errors) for unified diff text and an optional number/title map.

    Rows are (number, path, title) tuples, one per distinct citation per file.
    Inline Markdown links on an added line are checked against their own labels.
    """
    titles = {} if refs is None else {int(number): title for number, title in refs.items()}
    citations = set()
    errors = set()
    for path, line in _markdown_additions(patch):
        numbers = {int(number) for pattern in (MENTION, TARGET) for number in pattern.findall(line)}
        for label, url in LINK.findall(line):
            target = TARGET.search(re.split(r"[?#]", url, maxsplit=1)[0])
            if target is None:
                continue
            labels = LABEL.findall(label)
            if not labels and re.fullmatch(r"[0-9]+", label.strip()):
                labels = [label.strip()]
            for number in map(int, labels):
                numbers.add(number)
                if number != int(target[1]):
                    errors.add(f"{path}: link text #{number} does not match URL #{int(target[1])}")
        citations.update((path, number) for number in numbers)

    rows = []
    for path, number in sorted(citations):
        if refs is not None and number not in titles:
            errors.add(f"{path}: #{number} is missing from refs")
        rows.append((number, path, titles.get(number, "unverified")))
    return rows, sorted(errors)


def fetch_refs(repository, token):
    """Fetch both issues and PRs, open and closed, from GitHub's issues API."""
    from urllib.request import Request, urlopen

    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repository) or any(
        part in (".", "..") for part in repository.split("/")
    ):
        raise ValueError("GITHUB_REPOSITORY must be owner/repository")
    if not token:
        raise ValueError("--fetch requires GITHUB_TOKEN")

    refs = {}
    page = 1
    while True:
        request = Request(
            f"https://api.github.com/repos/{repository}/issues?state=all&per_page=100&page={page}",
            headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"},
        )
        with urlopen(request, timeout=30) as response:
            batch = json.load(response)
        for item in batch:
            refs[str(item["number"])] = item["title"]
        if len(batch) < 100:
            return refs
        page += 1


def _cell(value):
    return " ".join(str(value).splitlines()).replace("\\", "\\\\").replace("|", "\\|")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("patch", nargs="?", type=Path, metavar="PATCH")
    parser.add_argument("--refs", type=Path, help="local JSON number-to-title map")
    parser.add_argument("--fetch", type=Path, metavar="OUTFILE",
                        help=f"host only: fetch GITHUB_REPOSITORY (default: {DEFAULT_REPOSITORY}) "
                             "using GITHUB_TOKEN")
    args = parser.parse_args(argv)

    if args.fetch is not None:
        if args.patch is not None or args.refs is not None:
            parser.error("--fetch cannot be combined with PATCH or --refs")
        try:
            refs = fetch_refs(os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPOSITORY),
                              os.environ.get("GITHUB_TOKEN"))
            args.fetch.write_text(json.dumps(refs, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"docs_refs: {exc}", file=sys.stderr)
            return 1
        return 0

    if args.patch is None:
        parser.error("PATCH or --fetch is required")
    try:
        refs = None
        if args.refs is not None:
            refs = json.loads(args.refs.read_text(encoding="utf-8"))
            if not isinstance(refs, dict) or not all(
                re.fullmatch(r"[0-9]+", number) and isinstance(title, str)
                for number, title in refs.items()
            ):
                raise ValueError("--refs must contain a JSON object mapping numbers to titles")
        rows, errors = check_refs(args.patch.read_text(encoding="utf-8"), refs)
    except (OSError, ValueError) as exc:
        print(f"docs_refs: {exc}", file=sys.stderr)
        return 1

    print("| Number | File | Title |\n| --- | --- | --- |")
    for number, path, title in rows:
        print(f"| #{number} | {_cell(path)} | {_cell(title)} |")
    print()
    if errors:
        for error in errors:
            print(f"- {_cell(error)}")
        return 1
    print("Docs references: OK" if rows else "Docs references: none cited")
    return 0


if __name__ == "__main__":
    sys.exit(main())
