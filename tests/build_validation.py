"""Run FW07 proof cases, including fresh base and candidate checkouts on Linux Docker."""
import base64
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/"runtime/build-validation"),str(ROOT/"tests/fixtures/repository-builds")]
from fixture import create_repository, docker_skip_reason
from validator import Validator
from isolation import DOCKER, canonical, digest

IMAGE="python@sha256:5f0cc9bc924d72614831d2b1575de5d7c4114609a0d42ca60dfc2f0abca10dd6"

DOCKER_SKIP=docker_skip_reason()


@unittest.skipIf(DOCKER_SKIP,DOCKER_SKIP)
class Validation(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        repo=Path(tmp.name)/"source"
        m=create_repository(repo)
        self.submit=json.loads((ROOT/"contracts/build-v1/examples/retry-exchange.json").read_text())[0]
        inp=self.submit["inputs"]
        inp["base_sha"]=m["base_sha"]
        criterion=inp["criteria"][0]
        criterion["test_inputs_digest"]=m["test_inputs_digest"]
        inp["contract_digest"]=digest(canonical(inp["criteria"]).encode())
        subprocess.run(DOCKER+["pull",IMAGE],check=True,stdout=subprocess.DEVNULL)
        image=subprocess.check_output(DOCKER+["image","inspect","--format","{{.Id}}",IMAGE],text=True).strip()
        inp["runtime_digest"]=image
        self.submit["identity"]["input_digest"]=digest(canonical(inp).encode())
        self.profile=dict(argv=["python3","-E","-s","-B","test_weekend.py"],patch=str(ROOT/"tests/fixtures/repository-builds/regression.patch"),
                          digest=m["test_inputs_digest"],assertion=criterion["assertion"],failure_exit=1,
                          failure_line="AssertionError: 2 != 1 : Weekend days are excluded",pass_line="OK")
        self.cfg=dict(principal=inp["principal"],repository=inp["repository"],mirror=str(repo),base_ref=inp["base_ref"],
                      image=image,timeout_seconds=20,profiles={criterion["profile"]:self.profile})
        raw=subprocess.check_output(["git","-C",str(repo),"pack-objects","--stdout","--revs"],
                                    input=(m["fixed_sha"]+"\n^"+m["base_sha"]+"\n").encode())
        self.can=dict(head_sha=m["fixed_sha"],pack=base64.b64encode(raw).decode())

    def proof(self):
        return Validator(self.cfg).validate(self.submit,self.can,self.can["head_sha"],1,2)[0]["proof"]

    def test_same_immutable_test_base_fails_and_head_passes(self):
        proof=self.proof()
        self.assertEqual((proof["verdict"],proof["base_exit"],proof["head_exit"]),("verified",1,0))
        self.assertEqual(proof["head_sha"],self.can["head_sha"])

    def test_passing_base_setup_failure_and_narrative(self):
        self.profile["argv"]=["python3","-c","print('OK')"]
        self.assertEqual(self.proof()["base_result"],"passed")
        self.profile["argv"]=["/absent"]
        self.assertEqual(self.proof()["base_result"],"setup_error")
        self.profile["argv"]=["python3","-c","print('Success!'); print('AssertionError: 2 != 1 : Weekend days are excluded'); raise SystemExit(1)"]
        self.assertEqual(self.proof()["verdict"],"failed")

    def test_head_swap_and_changed_bundle(self):
        with self.assertRaisesRegex(ValueError,"Stale"):
            Validator(self.cfg).validate(self.submit,self.can,"c"*40,1,2)
        self.profile["digest"]="wrong"
        with self.assertRaisesRegex(ValueError,"bundle"):
            self.proof()


if __name__=="__main__":
    unittest.main()
