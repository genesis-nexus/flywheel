import sys
sys.path.insert(0, ".")
from duration import parse_duration

good = {"1h30m": 5400, "2d": 172800, "90": 90, "45s": 45, "1h 15m 10s": 4510, " 3M ": 180,
        "1D2H3M4S": 93784, "0s": 0, "10m5s": 605, "5 m": 300}
for text, want in good.items():
    got = parse_duration(text)
    assert got == want and isinstance(got, int), "parse_duration(%r) = %r, want %r" % (text, got, want)
for bad in ("", "   ", "5x", "1h1h", "m", "1.5h", "-5m", "1h30", "abc", "1h,30m"):
    try:
        parse_duration(bad)
    except ValueError:
        pass
    else:
        raise AssertionError("parse_duration(%r) should raise ValueError" % bad)
print("duration: ok")
