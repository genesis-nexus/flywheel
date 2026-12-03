"""Git evidence round trip and isolated runner integration (Docker on Linux CI)."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runner.hermes_coding import CHECKOUT, DIFF, VERIFY, CodingError, CodingJobs, coding_artifact, load_profile


class CodingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.repo), *args], text=True).strip()
        git("init", "-q")
        (self.repo / "value").write_text("before\n")
        git("add", "value")
        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "base")
        self.base = git("rev-parse", "HEAD")
        self.tree = git("rev-parse", "HEAD^{tree}")
        self.profile = dict(repository="acme/fixture", checkout="repo", revision=self.base,
                            hermes_image="localhost/flywheel-coding-fixture:test", verifier_image="localhost/flywheel-coding-fixture:test",
                            network="none", model="fixture", base_url="http://model/v1", check="/opt/check")
        self.path = self.root / "profile.json"
        self.path.write_text(json.dumps(self.profile))
        self.job = dict(instruction="Edit value", brief="change it", feedback="", previous=None)

    def test_idempotent_lease_survives_retry_and_reopen(self):
        key = str(uuid.uuid4())
        job = dict(self.job, lease_id=key)
        calls = []
        def run():
            calls.append(1)
            return {"body": "one artifact"}
        path = self.root / "jobs.sqlite"
        jobs = CodingJobs(path)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: jobs.execute(key, job, run), range(2)))
        self.assertEqual(results[0], results[1])
        self.assertEqual(CodingJobs(path).execute(key, job, run), results[0])
        with self.assertRaises(CodingError):
            jobs.execute(key, dict(job, brief="different"), run)
        self.assertEqual(len(calls), 1)

    def test_profile_pins_source_and_forbids_host_network(self):
        self.assertEqual(load_profile(self.path)["checkout"], str(self.repo))
        for item in (dict(revision="main"), dict(network="host"), dict(check="./check")):
            self.path.write_text(json.dumps(dict(self.profile, **item)))
            with self.assertRaises(CodingError):
                load_profile(self.path)

    @unittest.skipIf(os.name == "nt", "POSIX helper scripts")
    def test_patch_reconstruction(self):
        inputs = self.root / "inputs"
        work = self.root / "work"
        work.mkdir()
        inputs.mkdir()
        with (inputs / "base.pack").open("wb") as out:
            subprocess.run(["git", "-C", str(self.repo), "pack-objects", "--revs", "--stdout"],
                           input=self.tree.encode()+b"\n", stdout=out, check=True)
        def helper(script, name, *args, check=True):
            sandbox = self.root / name
            sandbox.mkdir()
            # Run the exact Git commands from the container in separate temp directories.
            script = script.replace("/tmp", str(sandbox)).replace("/inputs", str(inputs)).replace("/work", str(work))
            return subprocess.run(["sh","-c",script,name,self.tree,*args], cwd=work, capture_output=True,check=check)
        helper(CHECKOUT, "checkout")
        (work / "value").write_text("after\n")
        (work / "added").write_text("new\n")
        patch = helper(DIFF, "diff").stdout
        self.assertIn(b"new file mode", patch)
        (inputs / "candidate.patch").write_bytes(patch)
        check = self.root / "check"
        check.write_text('#!/bin/sh\ntest "$(cat value)" = after && test -f added\n')
        check.chmod(0o755)
        self.assertEqual(helper(VERIFY, "verify", str(check)).returncode, 0)
        self.assertNotEqual(helper(VERIFY, "missing", str(self.root / "absent"), check=False).returncode, 0)
        self.assertEqual((self.repo / "value").read_text(), "before\n")

    @unittest.skipUnless(os.getenv("FLYWHEEL_TEST_CODING_DOCKER"), "requires a Linux Docker daemon")
    def test_docker_receipts(self):
        # The CLI fixture substitutes only the model-driven edit. Docker, checkout,
        # patch capture and the separate independent verification command are real.
        context = self.root / "image"
        context.mkdir()
        (context/"hermes").write_text(
            '#!/bin/sh\nset -eu\ntest "$(id -u)" = 65532\ntest "$1" = chat\n'
            'test ! -e /inputs/base.pack\ncat >/dev/null\nv=$(cat value)\ncase "$v" in old) echo new;; before) echo after;; *) exit 1;; esac > value\n')
        (context/"check").write_text('#!/bin/sh\nset -eu\ntest -z "${OPENAI_API_KEY:-}"\n'
                                    'case "$(cat value)" in after|new) echo checked;; *) exit 1;; esac\n')
        (context/"Dockerfile").write_text("FROM docker.io/library/alpine:3.22\nRUN apk add --no-cache git\n"
                                          "COPY hermes /usr/local/bin/hermes\nCOPY check /opt/check\n"
                                          "RUN chmod 755 /opt/check /usr/local/bin/hermes\n")
        engine = os.getenv("FLYWHEEL_TEST_ENGINE","docker")
        subprocess.run([engine,"build","-q","-t",self.profile["hermes_image"],str(context)],check=True)
        profile = dict(load_profile(self.path),container_engine=engine)
        passed = coding_artifact(profile, self.job)
        patch = passed["body"].split("\n\nPatch:\n", 1)[1].encode()
        self.assertIn(hashlib.sha256(patch).hexdigest(), passed["body"])
        self.assertIn("checked", passed["body"])
        self.assertTrue(passed["tests_passed"])
        missing = coding_artifact(dict(profile,check="/opt/missing"),self.job)
        self.assertFalse(missing["tests_passed"])
        self.assertIn("exit 127",missing["body"])
        self.assertEqual((self.repo/"value").read_text(),"before\n")


if __name__ == "__main__":
    unittest.main()
