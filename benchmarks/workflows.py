"""Prepare paired Git revisions and score independently adjudicated workflow runs."""
import argparse
import difflib
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

# Every expression and assertion here is a fixed, operator-owned fixture.
CASES = [
    ("minute_blocks","seconds","return seconds // 60","return (seconds + 59) // 60",[(0,0),(1,1),(60,1),(61,2)],"Bill partial minutes as whole minutes."),
    ("in_window","hour","return 9 <= hour <= 17","return 9 <= hour < 17",[(8,False),(9,True),(16,True),(17,False)],"Use a half-open 09:00–17:00 window."),
    ("last_page","count","return count // 10","return (count + 9) // 10",[(0,0),(9,1),(10,1),(19,2)],"Include a final partial page of ten records."),
    ("initials","name","return name[:1]","return ''.join(word[0] for word in name.split())",[("", ""),("Ada Lovelace","AL")],"Return one initial per whitespace-delimited word."),
    ("without_last","values","return values[1:]","return values[:-1]",[([],[]),([1,2,3],[1,2])],"Drop the last entry while preserving order."),
    ("shipping","cents","return 0 if cents > 5000 else 495","return 0 if cents >= 5000 else 495",[(4999,495),(5000,0),(5001,0)],"Apply free shipping starting at 5000 cents."),
    ("display_id","number","return str(number)","return str(number).zfill(4)",[(7,"0007"),(12345,"12345")],"Left-pad numeric display identifiers to four characters."),
    ("safe_port","number","return 0 <= number < 65535","return 1 <= number <= 65535",[(0,False),(1,True),(65535,True),(65536,False)],"Accept ports 1 through 65535 inclusive."),
    ("last_field","text","return text.split(',')[0]","return text.split(',')[-1]",[("a,b","b"),("abc","abc")],"Read the final comma-delimited field."),
    ("has_balance","cents","return cents >= 0","return cents > 0",[(-1,False),(0,False),(1,True)],"Distinguish positive balances from zero."),
]


def source(case, expression):
    name,args,*_ = case
    return f'def {name}({args}):\n    """{case[-1]}"""\n    {expression}\n'


def prepare(directory):
    directory.mkdir(exist_ok=False,parents=True)
    repo = directory/"repository"; repo.mkdir()
    env = dict(os.environ,GIT_AUTHOR_DATE="2000-01-01T00:00:00Z",GIT_COMMITTER_DATE="2000-01-01T00:00:00Z",
               GIT_CONFIG_GLOBAL=os.devnull,GIT_CONFIG_NOSYSTEM="1")
    def git(*args):
        return subprocess.check_output(["git","-C",str(repo),"-c","user.name=Benchmark","-c","user.email=benchmark@example.invalid",
                                        "-c","core.autocrlf=false",*args],text=True,env=env).strip()
    git("init","-q","--template=","-b","tasks")
    tickets = []
    for i,case in enumerate(CASES,1):
        name,args,bad,good,checks,task = case
        (repo/(name+".py")).write_bytes(source(case,bad).encode())
        tickets.append(dict(id=f"T{i:02}",brief=task,file=name+".py",acceptance=checks))
    git("add",".");git("commit","-qm","Coding task base"); revision=git("rev-parse","HEAD")
    git("switch","-qc","review-base")
    for case in CASES:
        (repo/(case[0]+".py")).write_bytes(source(case,case[3]).encode())
    git("commit","-qam","Reviewed behavior"); review_base=git("rev-parse","HEAD")
    reviews=[]
    for i,case in enumerate(CASES,1):
        name,args,bad,good,checks,task=case
        git("switch","-q","--detach",review_base)
        original=source(case,good)
        faulty=i%2==1
        changed=source(case,bad if faulty else good.replace("return ","return (")+")")
        path=name+".py";(repo/path).write_bytes(changed.encode())
        git("commit","-qam",f"Candidate {i}");head=git("rev-parse","HEAD")
        git("branch",f"review-{i:02}",head)
        diff=list(difflib.unified_diff(original.splitlines(),changed.splitlines(),lineterm=""))[2:]
        reviews.append(dict(id=f"P{i:02}",base=review_base,head=head,repository="fixture/workflows",
                            number=i,files=[dict(filename=path,patch="\n".join(diff))],defective=faulty))
    git("switch","-q","tasks")
    manifest=dict(revision=revision,tickets=tickets,reviews=reviews)
    wrappers=directory/"ticket-checks";wrappers.mkdir()
    for ticket in tickets:
        check=wrappers/ticket["id"]
        check.write_bytes(("#!/bin/sh\nexec python3 -B /opt/flywheel-bench/check_ticket.py "+ticket["id"]+"\n").encode())
        check.chmod(0o755)
    observations=dict(coding=[dict(ticket=t["id"],system=system,revision=revision,model=None,budget=None,cost=None,
                                   seconds=None,interventions=None,reviewer=None,receipt=None,accepted=None)
                              for t in tickets for system in ("flywheel","openhands")],
                      reviews=[dict(id=r["id"],head=r["head"],receipt=None,reviewer=None,true_finding=None,
                                    raised_finding=None) for r in reviews])
    (directory/"observations.template.json").write_text(json.dumps(observations,indent=2))
    (directory/"manifest.json").write_text(json.dumps(manifest,indent=2))
    return manifest


def check_value(number):
    return type(number) in (int,float) and math.isfinite(number) and number>=0


def score(manifest, observations):
    tickets={t["id"] for t in manifest["tickets"]}
    reviews=manifest["reviews"]
    if (len(manifest["tickets"])!=10 or len(tickets)!=10 or len(reviews)!=10 or len({r["id"] for r in reviews})!=10
            or len({r["head"] for r in reviews})!=10 or not re.fullmatch("[0-9a-f]{40}",manifest["revision"])
            or any(type(r["defective"]) is not bool for r in reviews) or sum(r["defective"] for r in reviews)!=5):
        raise ValueError("Use ten distinct coding tickets and five defective and five clean review controls")
    expected={(t,s) for t in tickets for s in ("flywheel","openhands")}
    pairs={}
    for row in observations["coding"]:
        key=(row["ticket"],row["system"])
        if key in pairs or key not in expected or row["revision"]!=manifest["revision"]:
            raise ValueError("Unexpected or duplicate benchmark observation")
        if (not row.get("model") or not row.get("reviewer") or not row.get("receipt")
                or type(row["accepted"]) is not bool or not check_value(row["seconds"]) or not row["seconds"]
                or type(row["interventions"]) is not int or row["interventions"]<0
                or not check_value(row["budget"]) or not check_value(row["cost"]) or row["cost"]>row["budget"]):
            raise ValueError("Incomplete or out-of-budget observation")
        pairs[key]=row
    if set(pairs)!=expected or len({(r["model"],r["budget"]) for r in pairs.values()})!=1:
        raise ValueError("Use the same model, budget and pinned revision for both systems on all ten tickets")
    if len({r["receipt"] for r in pairs.values()}) != len(pairs):
        raise ValueError("Each observed run must have its own receipt")
    summary={}
    for system in ("flywheel","openhands"):
        rows=[row for (_,s),row in pairs.items() if s==system]
        summary[system]={key:sum(row[key] for row in rows) for key in ("accepted","seconds","cost","interventions")}
    truth={r["id"]:r for r in manifest["reviews"]}; seen=set(); found=alarms=0
    for row in observations["reviews"]:
        case=truth[row["id"]]
        if (row["id"] in seen or row["head"]!=case["head"] or not row.get("reviewer") or not row.get("receipt")
                or type(row["true_finding"]) is not bool or type(row["raised_finding"]) is not bool
                or row["true_finding"] and (not row["raised_finding"] or not case["defective"])):
            raise ValueError("Invalid review adjudication")
        seen.add(row["id"]);found+=row["true_finding"];alarms+=not case["defective"] and row["raised_finding"]
    if seen!=set(truth):
        raise ValueError("Adjudicate all ten reviews")
    count=summary["flywheel"]["accepted"]
    return dict(coding=summary,true_findings=found,clean_false_alarms=alarms,
                passed=count>=8 and count>=summary["openhands"]["accepted"]-1 and found>=4 and alarms<=1)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="cmd",required=True)
    sub.add_parser("prepare").add_argument("directory",type=Path)
    review=sub.add_parser("review"); review.add_argument("manifest",type=Path);review.add_argument("profile",type=Path)
    scoring=sub.add_parser("score");scoring.add_argument("manifest",type=Path);scoring.add_argument("observations",type=Path)
    command=parser.parse_args()
    if command.cmd=="prepare":
        print(prepare(command.directory)["revision"]);return
    manifest=json.loads(command.manifest.read_text())
    if command.cmd=="score":
        result=score(manifest,json.loads(command.observations.read_text()));print(json.dumps(result,indent=2))
        raise SystemExit(0 if result["passed"] else 1)
    from runner.hermes_coding import load_profile
    from runner.pr_review import infer, report
    profile=load_profile(command.profile)
    for case in manifest["reviews"]:
        print(json.dumps(dict(case=case["id"],report=report(case,infer(profile,case,"")))),flush=True)

if __name__=="__main__":
    main()
