"""FW06 publisher crash and reconciliation acceptance against the FW03 remote."""
from copy import deepcopy
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"tests/fixtures/repository-builds"),str(ROOT/"crates/adapters/src/build_delivery")]
from fixture import HostedGit
from delivery import Publisher, delegated_receipt
from github import GitHub


class Delivery(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        trace=json.loads((ROOT/"contracts/build-v1/examples/retry-exchange.json").read_text())
        self.intent=next(e for e in trace if e["kind"]=="publish_intent")
        self.d=self.intent["destination"]
        self.remote=HostedGit(self.d["base_sha"],drop_once=["branch_push","draft_pr"])

    def open(self):
        p=Publisher(Path(self.tmp.name)/"publisher.db",self.remote,"owner-ada","fixture/calendar","refs/heads/main")
        self.addCleanup(p.db.close)
        p.record(self.intent)
        return p

    def test_enterprise_publication_uses_verified_clone_and_rotating_token(self):
        cfg = dict(repository="corp/project", repository_id=23, bot_login="app[bot]",
                   github_api_url="https://git.example/api/v3", github_git_url="https://git.example",
                   publication_audience="private_repository")
        clone = "https://git.example/corp/project.git"
        metadata = dict(id=23, clone_url=clone, visibility="private")
        token = Path(self.tmp.name) / "installation"
        token.write_text("first")
        with patch("github.build_opener") as opener:
            http = opener.return_value.open
            http.return_value.__enter__.return_value.read.return_value = json.dumps(metadata).encode()
            gh = GitHub.from_profile(cfg, None, object_store="/objects", token_file=token)
            first = http.call_args.args[0]
            self.assertEqual(first.full_url, "https://git.example/api/v3/repos/corp/project")
            self.assertEqual(first.get_header("Authorization"), "Bearer first")
            token.write_text("second")
            gh.api("/pulls")
            self.assertEqual(http.call_args.args[0].get_header("Authorization"), "Bearer second")
            with patch("github.subprocess.run") as git:
                git.return_value.returncode = 0
                gh.push("corp/project", "refs/heads/flywheel/test", None, "a"*40)
                args = git.call_args.args[0]
                self.assertEqual(args[-2], clone)
                self.assertIn("--config-env=http." + clone + ".extraHeader=FLYWHEEL_GIT_AUTH_HEADER", args)
                header = git.call_args.kwargs["env"]["FLYWHEEL_GIT_AUTH_HEADER"]
                self.assertEqual(base64.b64decode(header.split()[-1]), b"x-access-token:second")
                self.assertNotIn(header.split()[-1], " ".join(args))
            for override in (dict(repository_id=42), dict(github_git_url="https://wrong.example"),
                             dict(publication_audience="public_repository"), dict(github_api_url="http://git.example")):
                with self.subTest(override=override), self.assertRaises(ValueError):
                    GitHub.from_profile(dict(cfg, **override), "unused")

    def test_stop_and_reconnect_at_each_effect(self):
        self.open()
        for i,effect in enumerate(["branch_push","draft_pr"]):
            self.assertEqual(self.open().step(self.intent,effect,4+i*2)["status"],"unresolved")
            receipt=self.open().step(self.intent,effect,5+i*2)
            self.assertEqual(receipt["status"],"confirmed")
            self.assertEqual(delegated_receipt(self.intent,receipt,"pilot-native",5+i*2),receipt)
        self.assertEqual(receipt["draft_pr_number"],1)
        self.assertEqual((self.remote.pushes,len(self.remote.pulls)),(1,1))

    def test_conflict_and_cancel(self):
        pub=self.open()
        pub.cancel(self.intent)
        self.assertEqual(pub.step(self.intent,"branch_push",4)["status"],"unresolved")
        self.remote.inject_conflicting_head(self.d["head_ref"],"f"*40)
        self.assertEqual(pub.step(self.intent,"branch_push",5)["status"],"conflict")
        self.assertEqual(self.remote.pushes,0)

    def test_crash_after_arming_and_stale_evidence(self):
        pub=self.open()
        with patch.object(self.remote,"push",side_effect=SystemExit):
            with self.assertRaises(SystemExit):
                pub.step(self.intent,"branch_push",4)
        self.assertEqual(self.open().step(self.intent,"branch_push",4)["status"],"unresolved")
        self.assertEqual(self.remote.pushes,0)
        self.remote.inject_conflicting_head(self.d["head_ref"],self.d["head_sha"])
        with patch.object(self.remote,"lookup_pr",return_value={"number":1,"status":"confirmed"}):
            r=pub.step(self.intent,"draft_pr",5)
        self.assertEqual(r["status"],"conflict")
        for invalid in (dict(r,attempt=2),dict(r,seq=4),dict(r,destination={})):
            with self.assertRaises(ValueError):
                delegated_receipt(self.intent,invalid,"pilot-native",5)
        bad=deepcopy(self.intent)
        bad["destination"]["head_sha"]="0"*40
        with self.assertRaises(ValueError):
            pub.record(bad)


if __name__=="__main__":
    unittest.main()
