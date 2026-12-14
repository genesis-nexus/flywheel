"""Duration parsing."""
import re

UNITS = {"d": 86400, "h": 3600, "m": 60, "s": 1}
PART = re.compile(r"(\d+)\s*([dhms])\s*", re.I)


def parse_duration(text):
    text = text.strip()
    if not text:
        raise ValueError("empty duration")
    if text.isdigit():
        return int(text)
    total, seen, pos = 0, set(), 0
    while pos < len(text):
        match = PART.match(text, pos)
        if not match:
            raise ValueError("bad duration: %r" % text)
        unit = match.group(2).lower()
        if unit in seen:
            raise ValueError("repeated unit: %s" % unit)
        seen.add(unit)
        total += int(match.group(1)) * UNITS[unit]
        pos = match.end()
    return total
