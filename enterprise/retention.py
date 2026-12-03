"""Preview or apply a single-organization evidence retention policy on a stopped launcher."""
import argparse
import json
from pathlib import Path
from .policy import retention

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("state_dir",type=Path)
    parser.add_argument("--apply",action="store_true",help="Expire eligible terminal evidence and audit entries")
    args=parser.parse_args()
    database=args.state_dir/"hub.sqlite";receipts=args.state_dir/"hermes-coding.sqlite"
    if not database.is_file() or not receipts.is_file():
        parser.error("Choose the existing corporate launcher state directory")
    print(json.dumps(retention(database,args.apply,job_store=receipts),indent=2))
