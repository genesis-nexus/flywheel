"""Read-only provider adapters for configured connections."""
import base64
import hashlib
import json
import os
import re
from urllib.error import HTTPError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

MAX_ITEMS = 10000


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class RemoteError(ValueError):
    def __init__(self, status, retry=0):
        self.status = status
        self.retry = retry
        super().__init__(f"Provider returned HTTP {status}")


def fetch(url, headers, payload=None):
    if urlsplit(url).scheme != "https":
        raise ValueError("Provider connections require HTTPS")
    body = None if payload is None else json.dumps(payload).encode()
    request = Request(url, data=body, headers={"Content-Type": "application/json", **headers})
    try:
        with build_opener(NoRedirect()).open(request, timeout=25) as response:
            data = response.read(10_000_001)
    except HTTPError as e:
        retry = e.headers.get("Retry-After", "")
        raise RemoteError(e.code, int(retry) if retry.isdigit() else 0) from None
    if len(data) > 10_000_000:
        raise ValueError("Provider page exceeds the size limit")
    return json.loads(data)


def field(obj, path, default=""):
    for key in path.split("."):
        if not isinstance(obj, dict) or key not in obj:
            return default
        obj = obj[key]
    return obj


def plain(obj):
    if obj is None:
        return ""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict) and "text" in obj:
        return str(obj["text"])
    if isinstance(obj, dict) and "content" in obj:
        return "\n".join(filter(None, map(plain, obj["content"])))
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def item(key, title, body, ready, link, revision, evidence=None, valid=True):
    evidence = evidence or {}
    return dict(key=key, title=str(title), body=plain(body), ready=bool(ready),
                link=link, revision=str(revision or digest([title, body, evidence])),
                evidence=evidence, valid=bool(valid))


def jira(c, s, token, get):
    origin = c["site"].rstrip("/")
    deployment = c.get("deployment", "cloud")
    if deployment not in ("cloud", "data_center"):
        raise ValueError("Unknown Jira deployment")
    dc = deployment == "data_center"
    if dc and c.get("cloud_id"):
        raise ValueError("cloud_id applies only to Jira Cloud")
    base = ("https://api.atlassian.com/ex/jira/" + quote(c["cloud_id"], safe="")
            if c.get("cloud_id") else origin)
    auth = "Bearer " + token if dc else "Basic " + base64.b64encode(f'{c["email"]}:{token}'.encode()).decode()
    criteria = s.get("criteria_field") or "description"
    args = {"jql": s["selector"], "maxResults": 100,
            "fields": list(dict.fromkeys(["summary","description","updated","status","project",criteria]))}
    path = "/rest/api/2/search" if dc else "/rest/api/3/search/jql"
    if dc:
        args["startAt"] = 0
    seen = set()
    while True:
        page = get(base + path, {"Authorization": auth}, args)
        for row in page["issues"]:
            f = row["fields"]
            if c.get("projects") and f["project"]["key"] not in c["projects"]:
                continue
            ac = plain(f.get(criteria))
            body = plain(f.get("description"))
            if criteria != "description":
                body += "\nAcceptance criteria\n" + ac
            yield item(f'jira:{origin}:{row["id"]}', f["summary"], body,
                       f["status"]["name"] == s["ready"], origin + "/browse/" + row["key"],
                       f["updated"], {"issue":row["key"],"status":f["status"]["name"]}, ac.strip())
        if dc:
            start = args["startAt"]
            if page["startAt"] != start or type(page["total"]) is not int or page["total"] < 0:
                raise ValueError("Invalid Jira pagination")
            end = start + len(page["issues"])
            if end >= page["total"]:
                return
            if end == start or end >= MAX_ITEMS:
                raise ValueError("Incomplete or oversized Jira collection")
            args["startAt"] = end
            continue
        nxt = page.get("nextPageToken")
        if not nxt:
            if page.get("isLast") is False:
                raise ValueError("Incomplete Jira response")
            return
        if nxt in seen or len(seen)>=200:
            raise ValueError("Repeated Jira cursor")
        seen.add(nxt)
        args["nextPageToken"] = nxt


def github(c, s, token, get):
    headers = {"Authorization":"Bearer "+token,"Accept":"application/vnd.github+json"}
    repo = s["selector"]
    if s["kind"] == "projects":
        yield from projects(repo, s, headers, get)
        return
    if not re.fullmatch(r"[\w.-]+/[\w.-]+",repo) or ".." in repo.split("/"):
        raise ValueError("Use owner/repository")
    base = "https://api.github.com/repos/" + repo
    if s["kind"]=="pulls":
        from .pull_requests import pull_requests
        yield from pull_requests(base,repo,s,headers,get)
        return
    repo_id = get(base,headers)["id"]
    kind = s["kind"]
    segment = {"issues":"issues","dependabot":"dependabot/alerts","scanning":"code-scanning/alerts"}[kind]
    for page in range(1, 102):
        args = {"page":page,"per_page":100}
        if kind == "issues":
            args["state"] = "all"
        rows = get(base + "/" + segment + "?" + urlencode(args),headers)
        for a in rows:
            if kind == "issues":
                if "pull_request" in a:
                    continue
                labels = [v["name"] for v in a["labels"]]
                evidence = {"labels":labels}
                if s.get("recipe") == "issue-to-pr":
                    evidence["issue_number"] = a["number"]
                yield item("github:"+a["node_id"],a["title"],a["body"],
                           a["state"]=="open" and (not s["ready"] or s["ready"] in labels),
                           a["html_url"],a["updated_at"],evidence,bool(a["body"]))
                continue
            if kind == "dependabot":
                vuln = a["security_vulnerability"]
                title = "Update "+vuln["package"]["name"]
                evidence = {"package":vuln["package"],"manifest":a["dependency"]["manifest_path"],
                            "range":vuln["vulnerable_version_range"],"fix":vuln.get("first_patched_version"),
                            "severity":vuln["severity"]}
                match = not s["ready"] or s["ready"] == vuln["severity"]
                valid = bool(evidence["fix"])
            else:
                inst = a["most_recent_instance"]
                title = a["rule"]["description"] or a["rule"]["id"]
                evidence = {"rule":a["rule"]["id"],"tool":a["tool"]["name"],"ref":inst["ref"],
                            "location":inst.get("location"),"message":inst["message"]}
                match = not s["ready"] or s["ready"] == evidence["ref"]
                valid = True
            filters = s.get("filters", {})
            match = match and all(field(evidence,k)==v for k,v in filters.items())
            yield item(f'github:{repo_id}:{kind}:{a["number"]}',title,evidence,
                       a["state"]=="open" and match,a["html_url"],a.get("updated_at"),evidence,valid)
        if len(rows)<100:
            return
    raise ValueError("Narrow this repository scope")


PROJECT_QUERY = """query($id:ID!,$cursor:String,$field:String!){
 node(id:$id){... on ProjectV2{url items(first:100,after:$cursor){
 pageInfo{hasNextPage endCursor} nodes{id isArchived
 fieldValueByName(name:$field){... on ProjectV2ItemFieldSingleSelectValue{name}}
 content{__typename ... on Issue{id title body url updatedAt} ... on DraftIssue{id title body}}
 }}}}}"""


def projects(project, s, headers, get):
    cursor = None
    cursors = set()
    names = list(dict.fromkeys(s.get("project_fields", [])))
    if len(names)>12 or not all(isinstance(n,str) and 0<len(n)<=100 for n in names):
        raise ValueError("Select up to 12 named Project fields")
    declarations = "".join(f",$f{i}:String!" for i in range(len(names)))
    selections = " ".join(f"""v{i}:fieldValueByName(name:$f{i}){{
        ... on ProjectV2ItemFieldTextValue{{text}} ... on ProjectV2ItemFieldNumberValue{{number}}
        ... on ProjectV2ItemFieldDateValue{{date}} ... on ProjectV2ItemFieldSingleSelectValue{{name}}
        ... on ProjectV2ItemFieldIterationValue{{title startDate}} }}""" for i in range(len(names)))
    query = PROJECT_QUERY.replace("$field:String!", "$field:String!"+declarations).replace("content{__typename",selections+" content{__typename")
    variables = {f"f{i}":name for i,name in enumerate(names)}
    while True:
        data = get("https://api.github.com/graphql",headers,{"query":query,"variables":{**variables,
            "id":project,"cursor":cursor,"field":s.get("status_field") or "Status"}})
        if data.get("errors") or not data.get("data",{}).get("node"):
            raise ValueError("Project or linked content unavailable")
        board = data["data"]["node"]
        rows = board["items"]
        for row in rows["nodes"]:
            card = row.get("content")
            if not card:
                raise ValueError("Project contains inaccessible content")
            if card["__typename"] not in ("DraftIssue","Issue"):
                continue
            status = (row.get("fieldValueByName") or {}).get("name")
            draft = card["__typename"]=="DraftIssue"
            key = "project:"+row["id"] if draft else "github:"+card["id"]
            fields = {name:row.get(f"v{i}") for i,name in enumerate(names)}
            yield item(key,card["title"],card["body"],not row["isArchived"] and status==s["ready"],
                       card.get("url",board["url"]),digest([card,status,fields]),{"status":status,"project":project,"fields":fields},
                       bool(card["body"]) and not draft)
        if not rows["pageInfo"]["hasNextPage"]:
            return
        nxt = rows["pageInfo"]["endCursor"]
        if not nxt or nxt in cursors or len(cursors)>=200:
            raise ValueError("Incomplete project pagination")
        cursors.add(nxt)
        cursor = nxt


def qmetry(c, s, token, get):
    # Paths, request shape and field mappings come from the tenant's Open API profile.
    profile = c["collections"][s["selector"]]
    base = c["site"].rstrip("/")
    for p in range(101):
        args = dict(profile.get("parameters",{}))
        args[profile.get("page_field","startAt")] = profile.get("page_start",0) + p*profile.get("page_stride",profile.get("page_size",50))
        args[profile.get("size_field","maxResults")] = profile.get("page_size",50)
        url = base + "/" + profile["path"].lstrip("/")
        headers = {"apiKey":token}
        data = (get(url,headers,args) if profile.get("method","GET")=="POST"
                else get(url+"?"+urlencode(args),headers))
        rows = field(data,profile["rows"]) if profile.get("rows") else data
        if not isinstance(rows,list):
            raise ValueError("Check QMetry collection mapping")
        if profile.get("total_field") and len(rows) < min(profile.get("page_size",50), int(field(data,profile["total_field"])) - p*profile.get("page_size",50)):
            raise ValueError("Incomplete QMetry page. Check the requested page size")
        for row in rows:
            def val(name):
                return field(row,profile[name]) if name in profile else ""
            if val("id") in ("",None):
                raise ValueError("QMetry record missing mapped ID")
            evidence = {label:field(row,path) for label,path in profile.get("evidence",{}).items()}
            yield item(f'qmetry:{base}:{profile["project"]}:{profile["asset"]}:{val("id")}',
                       val("title"),val("body"),str(val("status"))==s["ready"],val("url"),
                       val("revision"),evidence,bool(val("body") or evidence))
        if profile.get("total_field"):
            if (p+1)*profile.get("page_size",50)>=int(field(data,profile["total_field"])):
                return
            if not rows:
                raise ValueError("Incomplete QMetry collection")
        elif len(rows)<profile.get("page_size",50):
            return
    raise ValueError("Narrow the QMetry collection")


def collect(connection, source, get=fetch):
    token = os.environ.get(connection["token_env"]) if "token_env" in connection else connection.get("token")
    if connection["provider"] == "github" and source["selector"] not in connection["resources"]:
        selector = source["selector"]
        canonical = next((r for r in connection["resources"] if isinstance(selector, str)
                          and source["kind"] != "projects" and r.lower() == selector.lower()), None)
        if not canonical:
            raise ValueError("Repository or Project is outside the connection scope")
        source = {**source, "selector":canonical}
    if connection["provider"] == "github" and connection.get("auth_method") == "app":
        from .github_repositories import app_read_token
        token = app_read_token(connection, source)
    if not token:
        raise ValueError("Connection token unavailable")
    if connection["provider"] == "jira":
        source = dict(source)
        projects = connection["projects"]
        if not projects or not all(re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", k) for k in projects):
            raise ValueError("Configure an allowed Jira project")
        source["selector"] = "project in (" + ",".join(projects) + ") AND (" + source["selector"] + ")"
    fn = {"jira":jira,"qmetry":qmetry,"github":github}[connection["provider"]]
    result = {}
    for row in fn(connection,source,token,get):
        if row["key"] in result and connection["provider"]=="qmetry":
            raise ValueError("Repeated QMetry record. Check collection ID and pagination mappings")
        result[row["key"]] = row
        if len(result)>MAX_ITEMS:
            raise ValueError("Narrow the collection before pulling")
    return list(result.values())
