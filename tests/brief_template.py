"""Pin the required structure of the Flywheel issue brief."""
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / ".github/ISSUE_TEMPLATE/flywheel-brief.md"
REQUIRED_SECTIONS = (
    "Why",
    "What to change",
    "Acceptance criteria",
    "Out of scope",
    "Files in scope",
)


class BriefTemplateTests(unittest.TestCase):
    def test_required_sections(self):
        text = TEMPLATE.read_text(encoding="utf-8")
        front_matter = re.match(r"\A---\n(.*?)^---[ \t]*$", text, re.MULTILINE | re.DOTALL)
        self.assertIsNotNone(front_matter, "Missing template front matter")
        name = re.search(r"^name:[ \t]*([^\n]*)", front_matter[1], re.MULTILINE)
        self.assertIsNotNone(name, "Missing front matter name")
        value = name[1].strip()
        self.assertTrue(value and not value.startswith("#") and value not in ("''", '""'),
                        "Empty front matter name")

        body = text[front_matter.end():]
        headings = list(re.finditer(r"^(#{1,2})[ \t]+(.+)$", body, re.MULTILINE))
        sections = []
        for index, heading in enumerate(headings):
            title = heading[2].strip()
            if heading[1] != "##" or title not in REQUIRED_SECTIONS:
                continue
            sections.append(title)
            end = headings[index + 1].start() if index + 1 < len(headings) else len(body)
            with self.subTest(section=title):
                self.assertTrue(body[heading.end():end].strip(), f"Empty section: {title}")
        self.assertEqual(tuple(sections), REQUIRED_SECTIONS)


if __name__ == "__main__":
    unittest.main()
