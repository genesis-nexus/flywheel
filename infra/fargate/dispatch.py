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
        # A cold-start failure can be retried in the next ten-minute window.
        key = f"{j['id']}/{j['attempt']}/{j['cursor']}/{now//600}"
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
    args = p.parse_args()
    with open(args.config) as f:
        config = json.load(f)
    base = os.environ["FLYWHEEL_CENTRAL_URL"].rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" and not (
        url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1", "::1")
    ):
        p.error("Use HTTPS or loopback HTTP for the central origin")
    req = Request(
        base + "/api/worker/demand",
        headers={"Authorization": "Bearer " + os.environ["FLYWHEEL_WORKER_TOKEN"]},
    )
    with build_opener(NoRedirect).open(req, timeout=15) as resp:
        jobs = json.load(resp)
    requests = list(plan(jobs, config, int(time.time())))
    if not args.apply:
        print(json.dumps(requests, indent=2))
        return
    import boto3

    ecs = boto3.client("ecs")
    for request in requests:
        result = ecs.run_task(**request)
        if result.get("failures") or not result.get("tasks"):
            raise RuntimeError(
                "ECS did not accept the task: " + str(result.get("failures"))
            )
        print(result["tasks"][0]["taskArn"])


if __name__ == "__main__":
    main()
