"""Collect bounded textual PR diffs and pin both comparison endpoints."""
import re
from .providers import item


def pull_requests(base, repo, spec, headers, get):
    for page in range(1,102):
        prs = get(f"{base}/pulls?state=open&per_page=100&page={page}",headers)
        for pr in prs:
            number = pr["number"]
            if type(number) is not int or number < 1:
                raise ValueError("Invalid GitHub PR number")
            labels = [x["name"] for x in pr["labels"]]
            ready = not pr["draft"] and (not spec["ready"] or spec["ready"] in labels)
            endpoint = f"{base}/pulls/{number}"
            ref = lambda p: (p["base"]["sha"],p["head"]["sha"])
            base_sha, head = ref(pr)
            if any(not re.fullmatch("[0-9a-f]{40}",v) for v in (base_sha,head)):
                raise ValueError("Invalid GitHub comparison revision")
            files = []
            complete = False
            if ready:
                details = get(endpoint,headers)
                if ref(details) != (base_sha, head):
                    raise ValueError("PR changed during collection. Retry the source.")
                if 0 < details["changed_files"] <= 100:
                    rows = get(endpoint+"/files?per_page=100",headers)
                    complete = len(rows)==details["changed_files"]
                    size = 0
                    for row in rows:
                        patch = row.get("patch")
                        if not isinstance(patch,str):
                            complete = False
                            break
                        size += len(patch.encode())
                        added = sum(x.startswith("+") for x in patch.splitlines())
                        removed = sum(x.startswith("-") for x in patch.splitlines())
                        if size > 200000 or (added,removed) != (row["additions"],row["deletions"]):
                            complete = False
                            break
                        files.append({"filename":row["filename"],"patch":patch})
                latest = get(endpoint,headers)
                if (ref(latest)!=(base_sha,head) or latest["state"]!="open" or latest["draft"]
                        or (spec["ready"] and spec["ready"] not in [v["name"] for v in latest["labels"]])):
                    raise ValueError("PR changed during collection. Retry the source.")
            evidence = dict(repository=repo,number=number,base=base_sha,head=head,complete=complete,
                            files=files if complete else [])
            body = f"Review functional changes in {repo}#{number}." if complete else "Complete text diff unavailable for this revision."
            yield item("github-pr:"+pr["node_id"],pr["title"],body,ready,f"https://github.com/{repo}/pull/{number}",
                       base_sha+".."+head,evidence,complete)
        if len(prs) < 100:
            return
    raise ValueError("Narrow the pull request source")
