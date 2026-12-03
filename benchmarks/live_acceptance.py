"""Time a fresh launcher setup from operator start through a human-reviewed draft PR."""
import argparse
import hashlib
import json
import os
import time
from urllib.error import HTTPError,URLError
from urllib.parse import urlsplit
from urllib.request import Request,build_opener
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from runner.publisher import NoRedirect


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--console",required=True);parser.add_argument("--repository",required=True)
    parser.add_argument("--issue",type=int,required=True);parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--timeout",type=int,default=3600)
    args=parser.parse_args()
    url=urlsplit(args.console)
    if (url.scheme!="https" and not (url.scheme=="http" and url.hostname in ("127.0.0.1","localhost"))
            or url.username or url.password or url.query or url.fragment):
        parser.error("Use a trusted HTTPS console or the loopback launcher")
    bearer=os.environ["FLYWHEEL_ACCEPTANCE_TOKEN"]; transport=build_opener(NoRedirect)
    def read(path):
        req=Request(args.console.rstrip("/")+path,headers={"Authorization":"Bearer "+bearer})
        with transport.open(req,timeout=8) as response:return json.load(response)
    if args.output.exists():parser.error("Choose a new evidence file")
    started=int(time.time());clock=time.monotonic()
    print("Timer started. Complete the fresh installation and review the sample issue.",flush=True)
    while time.monotonic()-clock<args.timeout:
        try:
            for card in read("/api/intake/board"):
                if (card.get("reference","").lower()!=f"{args.repository}#{args.issue}".lower()
                        or not card.get("issue_result",{}).get("pr")):continue
                rid=card["run"];run=read("/api/runs/"+rid);session=read("/api/coding/"+rid)
                if run["created_at"]<started or run["status"]!="completed":continue
                candidate=session["candidate"];receipt=session["receipt"]
                if (candidate.get("passed") is not True or candidate["exit_code"]!=0
                        or hashlib.sha256(candidate["patch"].encode()).hexdigest()!=candidate["digest"]
                        or candidate["repository"].lower()!=args.repository.lower() or not receipt):continue
                elapsed=round(time.monotonic()-clock,3)
                with args.output.open("x") as output:
                    json.dump(dict(started=started,elapsed_seconds=elapsed,under_30_minutes=elapsed<1800,
                                   run=rid,reviewer=run["reviewer"],base=candidate["base"],digest=candidate["digest"],
                                   pull_request=receipt["url"],test_output=candidate["output"]),output,indent=2)
                return 0 if elapsed<1800 else 1
        except HTTPError as exc:
            if exc.code not in (502,503,504):raise
        except (URLError,TimeoutError):
            pass
        time.sleep(2)
    raise SystemExit("Deadline elapsed without a new matching reviewed draft")

if __name__=="__main__":raise SystemExit(main())
