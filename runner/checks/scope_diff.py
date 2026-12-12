"""Check a Git/unified diff against the paths in a Flywheel brief."""

import argparse
import codecs
from pathlib import Path
import posixpath
import re


_HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@")
# Metadata-only changes without rename/copy headers repeat the path. Git
# leaves spaces unquoted, so match the repeated path instead of splitting.
_GIT_SAME = re.compile(r'a/(.+) b/\1|"a/((?:\\.|[^"\\])*)" "b/\2"')


def _brief_paths(text):
    paths = None
    for line in text.splitlines():
        if paths is None:
            if line.strip() == "## Files in scope":
                paths = set()
        elif re.match(r"^ {0,3}#{1,2}\s", line):
            break
        else:
            item = re.fullmatch(r"\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*", line)
            if item:
                paths.add(posixpath.normpath(item[1].strip("`")))
    return paths


def _path(raw, prefix=""):
    if raw.startswith('"'):
        raw = codecs.escape_decode(raw[1:-1].encode("utf-8", "surrogateescape"))[0]
        raw = raw.decode("utf-8", "surrogateescape")
    if raw == "/dev/null":
        return None
    return posixpath.normpath(raw.removeprefix(prefix))


def _patch_changes(text):
    touched, removed = set(), {}
    # A diff boundary cannot occur inside a hunk: every hunk line has a prefix.
    blocks = re.split(r"^diff --git ", text, flags=re.MULTILINE)
    touched.update(_file_changes(blocks[0], removed))
    for block in blocks[1:]:
        header, _, body = block.partition("\n")
        paths = _file_changes(body, removed)
        same = _GIT_SAME.fullmatch(header)
        if same:
            raw = same[1] if same[1] is not None else f'"{same[2]}"'
            paths.add(_path(raw))
        elif not paths - {None}:
            raise ValueError("could not read a Git diff header")
        touched.update(paths)
    touched.discard(None)
    if not touched and text.strip():
        raise ValueError("no file paths found in patch")
    return touched, removed


def _file_changes(text, removed):
    paths = set()
    before = after = 0
    old = markdown = None
    for line in text.split("\n"):
        if before or after:
            if line.startswith("-"):
                before -= 1
                if markdown is not None:
                    removed.setdefault(markdown, []).append(line[1:])
            elif line.startswith("+"):
                after -= 1
            elif line.startswith(" "):
                before -= 1
                after -= 1
            continue
        hunk = _HUNK.match(line)
        if hunk:
            before, after = (int(count) if count is not None else 1 for count in hunk.groups())
        elif line.startswith("--- "):
            old = _path(line[4:].split("\t", 1)[0], "a/")
            markdown = None
            paths.add(old)
        elif line.startswith("+++ "):
            new = _path(line[4:].split("\t", 1)[0], "b/")
            paths.add(new)
            markdown = next((p for p in (old, new) if p and p.endswith(".md")), None)
        elif line.startswith(("rename from ", "rename to ", "copy from ", "copy to ")):
            paths.add(_path(line.split(" ", 2)[2]))
    return paths


def check_scope(patch_text: str, brief_text: str) -> tuple[int, str]:
    """Return (exit status, report) for the supplied patch and brief texts."""
    allowed = _brief_paths(brief_text)
    if allowed is None:
        return 0, "Warning: brief has no '## Files in scope' section."
    try:
        touched, removed = _patch_changes(patch_text.replace("\r\n", "\n"))
    except ValueError as exc:
        return 1, f"Error: {exc}"

    report = []
    for path in sorted(touched):
        if path == ".github/workflows" or path.startswith(".github/workflows/"):
            report.append(f"Forbidden workflow path: {path!r}")
        elif path not in allowed:
            report.append(f"Out of scope: {path!r}")
    status = int(bool(report))
    for path, lines in sorted(removed.items()):
        report.append(f"Removed from {path!r}:")
        report.extend(f"- {line}" for line in lines)
    return status, "\n".join(report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("patch", type=Path)
    parser.add_argument("brief", type=Path)
    args = parser.parse_args()
    try:
        patch, brief = (p.read_text(encoding="utf-8", errors="surrogateescape")
                        for p in (args.patch, args.brief))
    except OSError as exc:
        parser.exit(1, f"Error: {exc}\n")
    status, report = check_scope(patch, brief)
    if report:
        print(report)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
