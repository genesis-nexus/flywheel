"""Independent, credential-free validation of a build candidate in two fresh containers."""
import base64
import json
from pathlib import Path
import re
import sys
import uuid

NATIVE = Path(__file__).resolve().parents[1] / "native-build"
sys.path.insert(0,str(NATIVE))
from isolation import DOCKER, Docker, GUEST, canonical, checkout_pack, digest, require, run

HERE = Path(__file__).resolve().parent


class Validator:
    def __init__(self, config):
        self.config = config
        self.docker = Docker()

    def execute(self, payload):
        name = "flywheel-validate-" + uuid.uuid4().hex
        helpers = GUEST.read_text().split("def main():",1)[0]
        try:
            self.docker.create(name,self.config,bootstrap=helpers+(HERE/"guest.py").read_text())
            code, output = run(DOCKER+["start","-ai",name],canonical(payload).encode(),
                               limit=65536,timeout=self.config["timeout_seconds"],check=False)
            state = json.loads(run(DOCKER+["inspect","--format","{{json .State}}",name]))
            if state["OOMKilled"] or state["Status"]!="exited" or state["ExitCode"]!=code:
                return 125,b""
            return code, output
        except (OSError,ValueError,TimeoutError):
            return 125,b""
        finally:
            self.docker.remove(name)

    def validate(self, submit, candidate, current_head, attempt, first_seq):
        inputs, identity = submit["inputs"], submit["identity"]
        cfg = self.config
        require(submit["protocol"]=="flywheel.build.v1" and submit["kind"]=="submit" and
                identity["input_digest"]==digest(canonical(inputs).encode()) and
                inputs["contract_digest"]==digest(canonical(inputs["criteria"]).encode()), "Changed contract")
        require(all(cfg[key]==inputs[key] for key in ("principal","repository","base_ref"))
                and inputs["runtime_digest"]==cfg["image"], "Validation profile denied")
        head = candidate["head_sha"]
        require(re.fullmatch("[0-9a-f]{40}",head) and head==current_head and head!=inputs["base_sha"],"Stale or unchanged candidate")
        require(len(candidate["pack"])<=6*1024*1024 and 1<=cfg["timeout_seconds"]<=600,"Invalid validator limits")
        self.docker.check(cfg)
        pack = base64.b64encode(checkout_pack(cfg,inputs)).decode()
        events=[]
        for criterion in inputs["criteria"]:
            profile=cfg["profiles"][criterion["profile"]]
            require(criterion["assertion"]==profile["assertion"],"Unknown assertion")
            patch=Path(profile["patch"]).read_bytes()
            require(len(patch)<=1024*1024 and digest(patch)==criterion["test_inputs_digest"]==profile["digest"],"Changed test bundle")
            base=inputs["base_sha"]
            payload=dict(base=base,base_pack=pack,argv=profile["argv"],test_patch=base64.b64encode(patch).decode())
            base_code, before=self.execute(dict(payload,head=base,candidate_pack=""))
            head_code, after=self.execute(dict(payload,head=head,candidate_pack=candidate["pack"]))
            failed_line=profile["failure_line"].encode()
            success=profile["pass_line"].encode()
            expected = base_code==profile["failure_exit"] and failed_line in before.splitlines()
            base_result=("expected_assertion" if expected else "passed" if base_code==0
                         else "setup_error" if base_code>=125 else "different_failure")
            passed=head_code==0 and success in after.splitlines()
            verdict=("verified" if expected and passed else "failed" if expected and 0<head_code<125 else "inconclusive")
            # Keep the digest over the bounded raw observations, with separate frame boundaries.
            log=digest(canonical([base_code,digest(before),head_code,digest(after)]).encode())
            proof=dict(**criterion,base_sha=base,head_sha=head,contract_digest=inputs["contract_digest"],
                       base_exit=base_code,head_exit=head_code,base_result=base_result,verdict=verdict,log_digest=log,
                       summary=f"Base: {base_result} (exit {base_code}). Candidate: {verdict} (exit {head_code}).")
            events.append(dict(protocol="flywheel.build.v1",kind="validation",identity=identity,attempt=attempt,
                               seq=first_seq+len(events),proof=proof))
        return events
