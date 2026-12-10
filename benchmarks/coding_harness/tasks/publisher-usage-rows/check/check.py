"""Hidden check for publisher-usage-rows, derived from the telemetry rows 2b33a84 added to tests/issue_to_pr.py.

Builds the hermes_activity table with its real columns (runner/extensions.py), opens it through intake.store.db like
the publisher does, and checks the usage the publisher gathers for a draft PR and the token lines that reach its body.
"""
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.getcwd())
os.environ.pop("FLYWHEEL_ORCHESTRATION_DSN", None)
from intake.store import db  # noqa: E402
from runner.publisher import draft_pr_body, reported_usage  # noqa: E402

ACTIVITY = """CREATE TABLE IF NOT EXISTS hermes_activity (
 run TEXT NOT NULL, attempt INTEGER NOT NULL, source TEXT NOT NULL, event TEXT NOT NULL,
 kind TEXT NOT NULL, at REAL NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(run,attempt,source,kind,event));"""
RID = "d783243f-9510-4214-9a16-ff4272195c18"
failures = []


def expect(ok, message):
    if not ok:
        failures.append(message)


def usage(rows):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "hub.sqlite"
        with db(path) as c:
            c.executescript(ACTIVITY)
            c.executemany("INSERT INTO hermes_activity VALUES(?,?,?,?,?,?,?)", rows)
        with db(path, write=False) as c:
            try:
                return reported_usage(c, RID, 1)
            except Exception as exc:  # noqa: BLE001
                return f"raised {type(exc).__name__}: {exc}"


good = [
    (RID, 0, "agent", "old", "response", 0, '{"input":999}'),
    (RID, 1, "agent", "current", "request", 1, '{"estimate":300}'),
    (RID, 1, "agent", "current", "response", 2, '{"input":30,"output":5}'),
    (RID, 1, "agent", "followup", "response", 3, '{"input":10,"output":0}'),
    ("other-run", 1, "agent", "current", "response", 4, '{"input":7}'),
]
expect(usage(good) == {"input": 40, "output": 5}, f"valid rows only: got {usage(good)}")

bad = [
    (RID, 1, "agent", "bad", "response", 5, "not json"),
    (RID, 1, "agent", "null", "response", 6, "null"),
    (RID, 1, "agent", "list", "response", 7, "[1]"),
    (RID, 1, "agent", "number", "response", 8, "12"),
    (RID, 1, "agent", "string", "response", 9, '"input"'),
    (RID, 1, "agent", "empty", "response", 10, ""),
    (RID, 1, "agent", "odd", "response", 11, '{"input":"3","output":-1,"total":true,"cached":2}'),
]
got = usage(good + bad)
expect(got == {"input": 40, "output": 5, "cached": 2},
       f"malformed and non-object rows must be skipped while valid rows still count: got {got}")
for row in bad[:-1]:
    alone = usage([row])
    expect(alone == {}, f"a lone {row[6]!r} payload should give no usage, got {alone}")

with tempfile.TemporaryDirectory() as tmp:
    with db(Path(tmp) / "empty.sqlite", write=False) as c:
        expect(reported_usage(c, RID, 1) == {}, "no telemetry table should give no usage")

if isinstance(got, dict):
    record = dict(issue=42, id=RID, digest="a" * 64, patch_summary=dict(added=0, modified=1, deleted=0),
                  tests_passed=True, check_name="value-check", model="fixture-model", wall_seconds=1.25, usage=got)
    body = draft_pr_body(record)
    expect("- Model: fixture-model\n- Wall seconds: 1.25\n- Input tokens: 40\n- Output tokens: 5\n- Cached tokens: 2" in body,
           "the draft PR body should carry the usage from the valid rows")

if failures:
    print("publisher-usage-rows: FAIL")
    for line in failures:
        print(" -", line)
    sys.exit(1)
print("publisher-usage-rows: ok")
