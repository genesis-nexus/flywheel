"""One reconciliation pass. Run on a timer with one owner-scoped task definition."""

import argparse
import hashlib
import json
import os
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def plan(jobs, config, now):
    for j in jobs[: int(config.get("max_dispatch_per_pass", 4))]:
        # Preview the logical step. Apply binds a physical generation under the fleet lock.
        key = f"{j['id']}/{j['attempt']}/{j['cursor']}"
        yield {
            "cluster": config["cluster"],
            "taskDefinition": config["task_definition"],
            "launchType": "FARGATE",
            "count": 1,
            "clientToken": hashlib.sha256(key.encode()).hexdigest(),
            "networkConfiguration": {
                "awsvpcConfiguration": {
                    "subnets": config["subnets"],
                    "securityGroups": config["security_groups"],
                    "assignPublicIp": "DISABLED",
                }
            },
            "overrides": {
                "containerOverrides": [
                    {
                        "name": "worker",
                        "environment": [{"name": "FLYWHEEL_RUN_ID", "value": j["id"]}],
                    }
                ]
            },
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("config")
    p.add_argument(
        "--apply", action="store_true", help="Submit the planned tasks to ECS"
    )
    p.add_argument("--usage-file", help="Import trusted, immutable billing lines")
    p.add_argument("--metrics", action="store_true")
    p.add_argument("--recover-task",nargs=2,metavar=("RESERVATION","TASK_ARN"),help="Verify a task ARN with ECS and resume reconciliation")
    args = p.parse_args()
    with open(args.config) as f:
        config = json.load(f)
    ledger = None
    if args.apply or args.metrics or args.usage_file or args.recover_task:
        if not os.environ.get("FLYWHEEL_ORCHESTRATION_DSN"):
            p.error("Applying capacity or accounting requires the shared orchestration authority")
        from capacity import Capacity
        ledger = Capacity(None,config)
    if args.recover_task:
        import boto3
        ledger.recover_arn(boto3.client("ecs"),*args.recover_task)
    if args.usage_file:
        with open(args.usage_file) as source:
            ledger.settle(json.load(source))
    if args.metrics:
        print(json.dumps(ledger.metrics(int(time.time())),indent=2))
    if (args.metrics or args.usage_file or args.recover_task) and not args.apply:
        return
    if args.apply:
        import boto3

        dispatch(config, ledger, boto3.client("ecs"))
    else:
        requests = list(plan(demand(config), config, int(time.time())))
        print(json.dumps(requests, indent=2))


def demand(config):
    base = os.environ["FLYWHEEL_CENTRAL_URL"].rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" and not (
        url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        raise ValueError("Use HTTPS or loopback HTTP for the central origin")
    grant_file=os.environ.get("FLYWHEEL_WORKER_GRANT_FILE")
    if grant_file:
        with open(grant_file) as secret:
            bearer=secret.read().strip()
    else:
        bearer=os.environ["FLYWHEEL_WORKER_TOKEN"]
    req = Request(
        base + ("/api/worker/builds" if config.get("job_kind")=="repository-build" else "/api/worker/demand"),
        headers={"Authorization": "Bearer " + bearer},
    )
    with build_opener(NoRedirect).open(req, timeout=15) as resp:
        jobs = json.load(resp)
    if config.get("job_kind")=="repository-build":
        jobs = [dict(id=j["submit"]["inputs"]["run_id"],owner=j["submit"]["inputs"]["principal"],
                     attempt=j["state"]["attempt"],cursor=0) for j in jobs if not j["state"]["outcome"] and not j["state"]["cancellation"]]
    return jobs


def dispatch(config, ledger, ecs):
    # An expired grant or unavailable hub must not suspend task deadlines.
    ledger.reconcile(ecs, int(time.time()), allow_launch=False)
    jobs = demand(config)
    now = int(time.time())
    for job, request in zip(jobs, plan(jobs, config, now)):
        ledger.reserve(job, request, now)
    ledger.reconcile(ecs, now)


if __name__ == "__main__":
    main()
