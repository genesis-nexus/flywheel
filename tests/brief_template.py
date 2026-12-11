"""Pin the required structure of the Flywheel issue brief."""
import os
from pathlib import Path
import re
import unittest

ROOT = Path(os.environ.get("FLYWHEEL_TEST_ROOT") or Path(__file__).resolve().parents[1])
TEMPLATE = ROOT / ".github/ISSUE_TEMPLATE/flywheel-brief.md"
REQUIRED_SECTIONS = (
    "Why",
    "What to change",
    "Acceptance criteria",
    "Out of scope",
    "Files in scope",
)


def problems(text):
    """Return what is wrong with a brief template; empty means it is valid."""
    found = []
    front_matter = re.match(r"\A---\n(.*?)^---[ \t]*$", text, re.MULTILINE | re.DOTALL)
    if front_matter is None:
        return ["Missing template front matter"]
    name = re.search(r"^name:[ \t]*([^\n]*)", front_matter[1], re.MULTILINE)
    if name is None:
        found.append("Missing front matter name")
    else:
        # A trailing YAML comment is not part of the value.
        value = re.sub(r"(^|[ \t])#.*$", "", name[1]).strip()
        if not value or value in ("''", '""'):
            found.append("Empty front matter name")

    body = text[front_matter.end():]
    # Headings inside fenced code blocks do not render as headings.
    headings, fence, offset = [], None, 0
    for line in body.splitlines(keepends=True):
        marker = re.match(r"[ \t]{0,3}(`{3,}|~{3,})", line)
        if marker:
            if fence is None:
                fence = marker[1][0]
            elif marker[1][0] == fence:
                fence = None
        elif fence is None:
            heading = re.match(r"(#{1,2})[ \t]+(.+?)[ \t]*$", line.rstrip("\r\n"))
            if heading:
                headings.append((heading[1], heading[2].strip(), offset, offset + len(line)))
        offset += len(line)
    sections = []
    for index, (hashes, title, _start, stop) in enumerate(headings):
        if hashes != "##" or title not in REQUIRED_SECTIONS:
            continue
        sections.append(title)
        end = headings[index + 1][2] if index + 1 < len(headings) else len(body)
        if not body[stop:end].strip():
            found.append(f"Empty section: {title}")
    if tuple(sections) != REQUIRED_SECTIONS:
        found.append(f"Sections {sections} != {list(REQUIRED_SECTIONS)}")
    return found


class BriefTemplateTests(unittest.TestCase):
    def test_required_sections(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        self.assertEqual(problems(text), [])

    def test_fenced_headings_do_not_count(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        front = re.match(r"\A---\n.*?^---[ \t]*$", text, re.MULTILINE | re.DOTALL)
        fenced = text[:front.end()] + "\n```\n" + text[front.end():] + "\n```\n"
        self.assertTrue(problems(fenced))

    def test_commented_empty_name_is_empty(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        for empty in ('name: "" # display name', "name: # display name", "name: ''"):
            with self.subTest(empty=empty):
                broken = re.sub(r"^name:[^\n]*", empty, text, count=1, flags=re.MULTILINE)
                self.assertIn("Empty front matter name", problems(broken))

    def test_commented_real_name_is_fine(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        ok = re.sub(r"^name:[^\n]*", 'name: "Brief" # display name', text, count=1, flags=re.MULTILINE)
        self.assertEqual(problems(ok), [])


if __name__ == "__main__":
    unittest.main()
