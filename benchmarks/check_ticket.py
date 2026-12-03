"""Independent verifier entry point. Run in the offline verifier container."""
import importlib.util
import sys
from pathlib import Path
from workflows import CASES

if __name__=="__main__":
    if len(sys.argv)!=2 or sys.argv[1] not in [f"T{i:02}" for i in range(1,11)]:
        raise SystemExit("Use a ticket ID from T01 to T10")
    case=CASES[int(sys.argv[1][1:])-1]
    name=case[0]
    spec=importlib.util.spec_from_file_location("candidate",Path.cwd()/(name+".py"))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    for arg,expected in case[4]:
        if getattr(module,name)(arg)!=expected:
            raise SystemExit(f"Failed acceptance check on {arg!r}")
    print(f"{len(case[4])} independent checks passed")
