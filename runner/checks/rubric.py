"""Score a candidate Git diff offline; exit 0 on pass, 1 on rubric failure.

Use --patch and --issue for the staged diff and Markdown brief, and optionally
--pr-body, --lessons, and --output for local files. JSON goes to stdout unless
--output is supplied. Lessons are reported as context, not executable rules.
"""

import argparse
import json
from pathlib import Path
import re


PATCH_LIMIT = 24_000
HEADING = re.compile(r" {0,3}#{1,6}[ \t]+(.+?)\s*#*\s*$")
SCOPE_PATH = re.compile(r"\s*(?:[-*+]\s+|\d+\.\s+)(?:`([^`]+)`|(\S+))")
REFERENCE = re.compile(
    r"https?://github\.com/[\w.-]+/[\w.-]+/(?:issues|pull)/([0-9]+)\b"
    r"|(?:(?<![\w#])|\b[\w.-]+/[\w.-]+)#([0-9]+)\b"
    r"|\b(?:PR|pull request|issue)[ \t]+([0-9]+)\b",
    re.IGNORECASE,
)
GIT_ESCAPE = re.compile(rb"\\([0-7]{3}|[abfnrtv\"\\])")
GIT_ESCAPES = dict(zip(b'abfnrtv"\\', b'\a\b\f\n\r\t\v"\\'))


def scope_paths(issue):
    """Read literal file paths and slash-terminated directories from the list."""
    paths = set()
    in_scope = False
    for line in issue.splitlines():
        heading = HEADING.fullmatch(line)
        if heading:
            if in_scope:
                break
            in_scope = heading[1].strip().casefold() == "files in scope"
        elif in_scope and (entry := SCOPE_PATH.match(line)):
            paths.add(entry[1] or entry[2])
    return paths


def git_path(token):
    """Decode the C-style quoting used by Git, including octal UTF-8 bytes."""
    if not token.startswith('"'):
        return token
    if not token.endswith('"') or len(token) < 2:
        return ""
    raw = token[1:-1].encode("utf-8", "surrogateescape")

    def unescape(match):
        code = match[1]
        return bytes([int(code, 8) if len(code) == 3 else GIT_ESCAPES[code[0]]])

    return GIT_ESCAPE.sub(unescape, raw).decode("utf-8", "surrogateescape")


def touched_paths(diff):
    """Read standard a/ and b/ Git diff sections, including metadata-only ones."""
    prefix, *sections = re.split(r"^diff --git ", diff, flags=re.MULTILINE)
    if prefix.strip():
        raise ValueError("Expected a Git diff with diff --git headers.")
    paths = set()
    for section in sections:
        header, _, body = section.partition("\n")
        transfer = {}
        for line in body.split("\n"):
            if line.startswith(("--- ", "@@", "GIT binary patch", "Binary files ")):
                break
            for key in ("rename from", "rename to", "copy from", "copy to"):
                if line.startswith(key + " "):
                    transfer[key] = git_path(line[len(key) + 1:])

        # Git leaves spaces unquoted in ordinary paths. Try each right-side
        # delimiter, and disambiguate using the same path or rename/copy metadata.
        for separator in re.finditer(r' (?="?b/)', header):
            old = git_path(header[:separator.start()])
            new = git_path(header[separator.end():])
            if not old.startswith("a/") or not new.startswith("b/"):
                continue
            before, after = old[2:], new[2:]
            if before and after and (
                transfer in ({"rename from": before, "rename to": after},
                             {"copy from": before, "copy to": after})
                if transfer else before == after
            ):
                paths.update((before, after))
                break
        else:
            raise ValueError("Could not identify both paths in a Git diff header.")
    return paths


def references(text):
    """Extract numbers in #N, PR/issue N, and GitHub issue/pull URL citations."""
    return {next(number for number in match.groups() if number is not None)
            for match in REFERENCE.finditer(text)}


def score(patch, issue, lessons=None, pr_body=""):
    """Score raw patch bytes using only the issue's path and citation allowlists."""
    diff = patch.decode("utf-8", "surrogateescape")
    allowed = scope_paths(issue)
    try:
        paths = touched_paths(diff)
    except ValueError as exc:
        scope_ok, scope_reason = False, str(exc)
    else:
        outside = sorted(path for path in paths if path not in allowed and not any(
            entry.endswith("/") and path.startswith(entry) for entry in allowed
        ))
        scope_ok = bool(allowed) and not outside
        if outside:
            scope_reason = "Outside Files in scope: " + ", ".join(map(json.dumps, outside)) + "."
        elif not allowed:
            scope_reason = "No paths listed under Files in scope."
        else:
            scope_reason = "All touched paths are listed under Files in scope."

    unknown = (references(diff) | references(pr_body)) - references(issue)
    citation_reason = (
        "Numbers not named in the issue: " + ", ".join("#" + n for n in sorted(unknown, key=lambda n: (len(n), n))) + "."
        if unknown else "All cited numbers are named in the issue."
    )
    size_reason = f"Patch is {len(patch):,} bytes; limit is under {PATCH_LIMIT:,} bytes."
    if lessons is None:
        size_reason += " No lessons file supplied or found; only the three fixed items were scored."
    items = [
        dict(id="scope", passed=scope_ok, reason=scope_reason),
        dict(id="citations", passed=not unknown, reason=citation_reason),
        dict(id="size", passed=len(patch) < PATCH_LIMIT, reason=size_reason),
    ]
    return {"items": items, "passed": all(item["passed"] for item in items)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--patch", required=True, type=Path, help="candidate Git diff")
    parser.add_argument("--issue", required=True, type=Path, help="Markdown issue text")
    parser.add_argument("--lessons", type=Path, help="optional lessons file; may be absent")
    parser.add_argument("--pr-body", type=Path, help="candidate PR body, if available")
    parser.add_argument("--output", type=Path, help="JSON output path (default: stdout)")
    args = parser.parse_args(argv)

    try:
        lessons = None
        if args.lessons is not None:
            try:
                lessons = args.lessons.read_text(encoding="utf-8")
            except FileNotFoundError:
                pass
        result = score(args.patch.read_bytes(), args.issue.read_text(encoding="utf-8"),
                       lessons, args.pr_body.read_text(encoding="utf-8") if args.pr_body else "")
        output = json.dumps(result, indent=2) + "\n"
        if args.output is None:
            print(output, end="")
        else:
            args.output.write_text(output, encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        parser.error(str(exc))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
