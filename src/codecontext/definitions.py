"""What counts as a definition, in each language the tool reads.

One table per language, because no single pattern describes them all: Go spells it
`func`, Rust `fn`, Java puts a modifier and a return type in front of a method, and
Python and JavaScript share almost nothing. Both the ranking in generator.py and the
node table in index.py ask this module, so a name that the map treats as a definition
is a name the index records as one.
"""
import re

JAVA_MODIFIERS = (r"(?:(?:public|protected|private|static|final|abstract|sealed|non-sealed|synchronized|"
                  r"native|default|strictfp)\s+)+")
TS_MODIFIERS = r"(?:(?:public|private|protected|static|async|readonly|override|abstract|declare)\s+)*"
KEYWORDS = frozenset("""if for while switch catch return else try do with using throw new delete typeof
instanceof await yield case default break continue import export package require function class struct
enum interface trait impl fn func def var let const type namespace module""".split())

# (language, is_method, pattern). The first pattern that matches a line names it.
DEFINITION_PATTERNS = (
    # Python
    ("python", False, re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)")),
    ("python", False, re.compile(r"^\s*class\s+([A-Za-z_]\w*)")),
    # Rust
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?"
                               r"(?:extern\s+\"[^\"]*\"\s+)?fn\s+([A-Za-z_]\w*)")),
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:unsafe\s+)?impl\b[^{]*?\bfor\s+([A-Za-z_]\w*)")),
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:unsafe\s+)?impl\s*(?:<[^>]*>)?\s*([A-Za-z_]\w*)")),
    ("rust", False, re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:unsafe\s+)?(?:trait|struct|enum|union)\s+([A-Za-z_]\w*)")),
    # Go
    ("go", False, re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)")),
    ("go", False, re.compile(r"^type\s+([A-Za-z_]\w*)\s+(?:struct|interface)\b")),
    # Java
    ("java", False, re.compile(r"^\s*" + JAVA_MODIFIERS + r"?(?:class|interface|enum|record|@interface)\s+([A-Za-z_$]\w*)")),
    ("java", True, re.compile(r"^\s*" + JAVA_MODIFIERS + r"(?:<[^>]+>\s+)?(?:[\w$<>\[\],.?]+\s+)?"
                              r"([A-Za-z_$][\w$]*)\s*\([^;{}]*\)?[^;{}]*[{;]\s*$")),
    # JavaScript and TypeScript
    ("javascript", False, re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")),
    ("javascript", False, re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")),
    ("javascript", False, re.compile(r"^\s*(?:export\s+)?(?:declare\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*"
                                     r"(?::[^=]+)?=(?!=)")),
    ("javascript", True, re.compile(r"^\s*" + TS_MODIFIERS + r"(?:get\s+|set\s+)?([A-Za-z_$][\w$]*)\s*\([^()]*\)"
                                    r"\s*(?::\s*[^{;]+)?\{\s*$")),
)

# Kept for callers that imported them from here or from generator.
DEFINITION = DEFINITION_PATTERNS[0][2]
TS_DEFINITION = DEFINITION_PATTERNS[11][2]


def is_definition(text):
    """The name a line defines, in whichever language it is written.

    The method forms (Java, JavaScript, TypeScript) only count when the line opens a
    block or ends a declaration, and never when the name is a keyword, so a call and
    a control statement are not mistaken for a definition.
    """
    stripped = text.strip()
    if not stripped or stripped.startswith(("#", "//", "*", "/*", "--")):
        return None
    for language, method, pattern in DEFINITION_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        name = match.group(1)
        if name in KEYWORDS:
            return None
        if method and text == text.lstrip():
            # A method is indented inside its type. At column 0 the same shape is a
            # statement or a call, not a declaration.
            continue
        return name
    return None


def kind_of(text):
    """Coarse node kind for a definition line: a type or a callable."""
    stripped = text.strip()
    for word in ("class ", "interface ", "enum ", "record ", "struct ", "trait ", "type ", "union "):
        if stripped.startswith(word) or f" {word}" in stripped[:60]:
            return "class"
    return "function"
