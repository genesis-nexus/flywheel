"""Regression controls for the native package's Metrics acceptance check."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from release_package import check_metrics

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from intake.gateway import gateway
from intake.service import Intake
from intake.store import db
from memory import metrics


class PackageMetrics(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        hub_db = Path(temp.name) / "hub.sqlite"
        self.journal = hub_db.with_name("context-metrics.sqlite")
        metrics.initialize(self.journal)
        with db(hub_db) as conn:
            conn.executescript((ROOT / "db/schema.sql").read_text())
        self.keys = {"developer": "fixture-developer", "reviewer": "fixture-reviewer"}
        users = [dict(id=user, token=token, role="reviewer" if user == "reviewer" else "editor")
                 for user, token in self.keys.items()]
        intake = Intake(hub_db, {"users": users}, {}, "")
        self.servers = []
        for _ in range(2):
            server = gateway(0, 0, intake, metrics_db=self.journal)
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            self.servers.append(server)

    def verify(self):
        hub, local = (f"http://127.0.0.1:{server.server_port}" for server in self.servers)
        check_metrics(ROOT, self.journal, hub, local, self.keys)

    def test_healthy_authenticated_consoles(self):
        self.verify()

    def test_unavailable_console(self):
        for server in self.servers:
            with self.subTest(port=server.server_port), patch.object(
                    server.RequestHandlerClass, "do_GET", lambda handler: handler.send(503, b"{}", "application/json")):
                with self.assertRaisesRegex(AssertionError, "503"):
                    self.verify()

    def check_wrong_count(self, multiplier):
        report = metrics.report

        def wrong_count(*args):
            result = report(*args)
            for row in result["operations"]:
                row["calls"] *= multiplier
            return result

        with patch.object(metrics, "report", wrong_count), self.assertRaisesRegex(AssertionError, "search calls"):
            self.verify()

    def test_http_200_missing_event(self):
        self.check_wrong_count(0)

    def test_http_200_double_count(self):
        self.check_wrong_count(2)

    def test_http_200_other_owner_can_see_event(self):
        report = metrics.report
        with patch.object(metrics, "report", lambda journal, owner, hours: report(journal, "developer", hours)):
            with self.assertRaisesRegex(AssertionError, "reviewer.*search calls"):
                self.verify()


if __name__ == "__main__":
    unittest.main()
