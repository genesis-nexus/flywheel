"""Exercise Issue-to-PR admission against the intake and hub ledgers offline."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from intake_sources import ROOT
from intake.providers import collect
from intake.service import Intake
from intake.store import db


class IntakeQueue(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "hub.db"
        with db(self.path) as c:
            c.executescript((ROOT / "db/schema.sql").read_text())
            c.execute("INSERT INTO templates VALUES('hermes-coding','{}')")
        owner = dict(id="dev", role="editor", central_token="fixture")
        profile = dict(provider="github", owners=["dev"], audience=["dev"],
                       resources=["o/r"], token="fixture")
        self.intake = Intake(self.path, {"users":[owner]}, {"gh":profile}, "unused", "o/r")
        self.issues = [dict(node_id=f"I_{n}", number=n, title=f"Issue {n}", body="Verify totals",
                            state="open", labels=[], html_url=f"https://github.com/o/r/issues/{n}",
                            updated_at="v1") for n in (3, 2, 1)]
        provider = patch("intake.service.collect", side_effect=self.collect)
        provider.start()
        self.addCleanup(provider.stop)

    def collect(self, profile, spec):
        return collect(profile, spec, get=lambda url, headers: self.issues if "?" in url else {"id":1})

    def create_source(self, **options):
        source = self.intake.create("dev", dict(kind="issue_to_pr", connection="gh", reviewer="dev",
                                                **options), False)["id"]
        for issue in self.issues:
            issue["labels"] = [{"name":"flywheel-ready"}]
        return source

    def assert_queue(self, admitted, queued):
        state = self.intake.state("dev")
        self.assertEqual([json.loads(entry["snapshot"])["evidence"]["issue_number"]
                          for entry in reversed(state["runs"])], admitted)
        self.assertEqual(sorted(row["key"] for row in state["items"] if row["state"] == "queued"),
                         [f"github:I_{n}" for n in queued])

    def test_default_limit_waits_for_finished_run(self):
        source = self.create_source(cap=3)
        self.assertEqual(self.intake.state("dev")["sources"][0]["spec"]["max_in_flight"], 1)
        # Previously saved sources have no limit in their spec.
        with db(self.path) as c:
            c.execute("UPDATE intake_sources SET spec=json_remove(spec,'$.max_in_flight') WHERE id=?", (source,))
        self.intake.pull("dev", source)
        self.assert_queue([1], [2, 3])
        self.intake.pull("dev", source)  # The pending receipt already reserves the slot.
        self.assert_queue([1], [2, 3])
        receipt = self.intake.state("dev")["runs"][0]
        with db(self.path) as c:
            snapshot = dict(template_id="hermes-coding", brief=receipt["brief"])
            c.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
                      ("run-1", "dev", "dev", "central", "review", 1, 0, json.dumps(snapshot)))
        self.assertEqual(self.intake.state("dev")["runs"][0]["run"], "run-1")
        self.intake.pull("dev", source)
        self.assert_queue([1], [2, 3])
        with db(self.path) as c:
            c.execute("UPDATE runs SET status='completed' WHERE id='run-1'")
        self.intake.pull("dev", source)
        self.assert_queue([1, 2], [3])

    def test_limit_two(self):
        source = self.create_source(max_in_flight=2)
        self.intake.pull("dev", source)
        self.assert_queue([1, 2], [3])
        self.intake.pull("dev", source)
        self.assert_queue([1, 2], [3])


if __name__ == "__main__":
    unittest.main()
