"""Heavy suite: large real repositories, several angles, one honest scorecard.

What this measures that the 25-case suites do not:

* scale. Five public repositories between 892 and 37,163 tracked files, each read
  through the package's own default scope, so the first table is what a user
  actually gets before they learn about --scope.
* retrieval on a usable scope. Four of those repositories, scoped to one
  subsystem each that fits under the 8 MB ceiling, against a ripgrep baseline
  given the same budget and the same words.
* question families. A definition, its callers, the tests that reach it, a
  behaviour asked in plain words, and a question with no answer in the tree.
* the MCP tools, scored against a mechanical ground truth rather than against
  what the map itself returned.

Every label is resolved from the checkout at the pinned revision: a label names a
file and an exact line, and building the case raises if that line is gone. Labels
for the mechanical families come from the repository (definition sites, call
sites, test files), not from any arm's output.

    python -m benchmarks.code_context.heavy --out /tmp/heavy
    python -m benchmarks.code_context.heavy --out /tmp/heavy --only scale
    python -m benchmarks.code_context.heavy --out /tmp/heavy --only retrieval
"""
import argparse
from hashlib import sha1
import os
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from codecontext import generator, mcp
from codecontext.index import build_index
from codecontext.scope import (EXCLUDED_PATHS, SKIPPED_SUFFIXES, Scope, Source, discover_paths,
                               matches)
from codecontext.tokens import counter as token_counter, download_vocabulary

CACHE = Path(os.environ.get("CODECONTEXT_TOKENIZER_CACHE", "/tmp/tokcache"))

BUDGETS = (600,)


# ---------------------------------------------------------------- repositories

REPOS = {
    "tokio": dict(path="/tmp/repos/tokio", language="rust", scope=None),
    "django": dict(path="/tmp/repos/django", language="python",
                   scope=("django/db", "django/conf", "django/core", "django/forms", "django/http",
                          "django/views", "tests/model_fields", "tests/queries")),
    "kubernetes": dict(path="/tmp/repos/kubernetes", language="go", scope=("pkg/scheduler",)),
    "next.js": dict(path="/tmp/repos/next.js", language="typescript",
                    scope=("packages/next/src/server", "packages/next/src/shared")),
    "grafana": dict(path="/tmp/repos/grafana", language="go", scope=None),
    # guava's source plus the tests for two of its packages is 9.2 MB, above the
    # default 8 MB ceiling, so it is read with the ceiling raised: the flag that
    # patch 0003 added.
    "guava": dict(path="/tmp/repos/guava", language="java",
                  scope=("guava/src", "guava-tests/test/com/google/common/base",
                         "guava-tests/test/com/google/common/collect"),
                  max_total_mb=12),
}

DEFINITION = {
    "python": re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)|^\s*class\s+([A-Za-z_]\w*)"),
    "rust": re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)"),
    "go": re.compile(r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)"),
    "java": re.compile(r"^\s*(?:(?:public|protected|private|static|final|abstract|sealed|synchronized|native|default|strictfp)\s+)*"
                       r"(?:(?:class|interface|enum|record)\s+([A-Za-z_$]\w*)|[\w$<>\[\],.?\s]+\s+([A-Za-z_$]\w*)\s*\([^;]*$)"),
    "typescript": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:function|class|const|let|interface|type)\s+([A-Za-z_$][\w$]*)"),
}

BORING = set("""new default main run call get set drop clone fmt eq ne cmp hash into from iter next
len add sub mul div write read open close start stop init update delete insert create load save
name value path file test setup teardown helper apply render build parse encode decode wrap inner
error kind type data node list map filter find count sort""".split())


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True, timeout=120)


def scoped(root, revision, subdirs):
    """A caller's scope: every tracked text file under those paths, policy applied."""
    listing = git(root, "ls-tree", "-r", "-l", "--full-tree", revision, "--", *subdirs)
    paths = []
    for row in listing.splitlines():
        meta, _, name = row.partition("\t")
        mode, kind, blob, size = meta.split()
        if kind != "blob" or mode not in ("100644", "100755"):
            continue
        if int(size) > 256 * 1024 or name.casefold().endswith(SKIPPED_SUFFIXES):
            continue
        if matches(name, EXCLUDED_PATHS) or "/locale/" in name:
            continue
        paths.append(name)
    return tuple(paths)


def is_test(path, language):
    name = path.rsplit("/", 1)[-1]
    if language == "go":
        return name.endswith("_test.go")
    if language == "typescript":
        return ".test." in name or ".spec." in name
    if language == "java":
        return "/test/" in path or name.endswith(("Test.java", "Tests.java", "TestCase.java"))
    if language == "rust":
        return "/tests/" in path or name.startswith("test_") or "tests.rs" in name
    return name.startswith("test") or name == "tests.py"


# ---------------------------------------------------------------------- cases

class Case:
    def __init__(self, ident, family, request, labels, repo, negative=False, budget=600, note=""):
        self.id, self.family, self.request = ident, family, request
        self.labels, self.repo, self.negative = labels, repo, negative
        self.budget, self.note = budget, note

    def as_dict(self):
        return dict(id=self.id, family=self.family, request=self.request, repo=self.repo,
                    negative=self.negative, budget=self.budget, note=self.note,
                    labels=[dict(path=p, line=l, role=r) for p, l, r in self.labels])


def resolve(snapshot, path, anchor):
    """The line a label points at, resolved now; a moved anchor raises."""
    lines = snapshot.lines(path)
    for number, text in enumerate(lines, 1):
        if anchor in text:
            return number
    raise AssertionError(f"{path}: anchor not found: {anchor!r}")


def mechanical_cases(repo, snapshot, language):
    """Definition, caller and test questions whose ground truth is the repository."""
    pattern = DEFINITION[language]
    definitions, occurrences, tests = {}, {}, {}
    for path in sorted(snapshot.files):
        for number, text in enumerate(snapshot.lines(path), 1):
            match = pattern.match(text)
            if match:
                name = match.group(1) or (match.lastindex and match.group(match.lastindex))
                definitions.setdefault(name, []).append((path, number, text.strip()))
            for name in re.findall(r"[A-Za-z_$][\w$]{5,}", text):
                occurrences[name] = occurrences.get(name, 0) + 1
                if is_test(path, language):
                    tests.setdefault(name, set()).add(path)

    def interesting(name):
        return (len(name) >= 6 and name.casefold() not in BORING and name in definitions
                and len(definitions[name]) == 1 and 3 <= occurrences.get(name, 0) <= 60)

    pool = sorted((name for name in definitions if interesting(name)), key=lambda n: sha1(n.encode()).hexdigest())
    cases, used = [], set()

    for name in pool[:4]:
        path, line, text = definitions[name][0]
        used.add(name)
        cases.append(Case(f"{repo}-def-{name}", "definition", f"Where is {name} defined?",
                          [(path, resolve(snapshot, path, text), "definition")], repo,
                          note=f"single definition of {name}"))

    callers = []
    for name in pool:
        if name in used:
            continue
        sites = []
        for path in sorted(snapshot.files):
            if is_test(path, language):
                continue  # a caller question is about production code
            for number, text in enumerate(snapshot.lines(path), 1):
                match = re.search(r"\b" + re.escape(name) + r"\s*\(", text)
                if not match or (path, number) == (definitions[name][0][0], definitions[name][0][1]):
                    continue
                before = text[:match.start()].rstrip()
                if not before or before.endswith("func") or text.lstrip().startswith("func "):
                    continue  # a declaration or an interface member, not a call
                sites.append((path, number, text.strip()))
        files = {p for p, _, _ in sites}
        if 2 <= len(files) <= 8 and len(sites) >= 2:
            callers.append((name, sites[:3]))
        if len(callers) == 3:
            break
    for name, sites in callers:
        used.add(name)
        cases.append(Case(f"{repo}-callers-{name}", "callers", f"Which code calls {name}?",
                          [(p, resolve(snapshot, p, text), "caller") for p, _, text in sites], repo,
                          note=f"{len(sites)} call sites"))

    for name in pool:
        if name in used or name not in tests:
            continue
        used.add(name)
        picked = sorted(tests[name])[:2]
        labels = []
        for path in picked:
            line = next(n for n, text in enumerate(snapshot.lines(path), 1) if name in text)
            labels.append((path, line, "test"))
        cases.append(Case(f"{repo}-tests-{name}", "tests", f"Which tests cover {name}?",
                          labels, repo, note=f"{len(tests[name])} test files reference it"))
        if sum(c.family == "tests" for c in cases) == 2:
            break
    return cases


# Hand-written behaviour questions: a plain-words question with no symbol name in
# it, and the implementation sites that answer it. These are the cases the tool
# claims to be for.
SEMANTIC = {
    "tokio": [
        ("Where does a worker take over a task another worker has queued?",
         [("tokio/src/runtime/scheduler/multi_thread/worker.rs", "fn steal_work(&mut self"),
          ("tokio/src/runtime/scheduler/multi_thread/worker.rs", "fn next_task(&mut self")]),
        ("Where is a task handed back to a worker after it was woken?",
         [("tokio/src/runtime/scheduler/multi_thread/handle.rs", "fn schedule(&self, task: Notified"),
          ("tokio/src/runtime/scheduler/multi_thread/worker.rs", "fn run_task(&self, task: Notified")]),
    ],
    "django": [
        ("Where is a field's value prepared before a model row is written?",
         [("django/db/models/fields/__init__.py", "def pre_save(self, model_instance, add):"),
          ("django/db/models/base.py", "def _do_insert")]),
        ("Where does a queryset turn into SQL text?",
         [("django/db/models/sql/compiler.py", "def as_sql(self, with_limits=True"),
          ("django/db/models/sql/query.py", "def get_compiler")]),
    ],
    "kubernetes": [
        ("Where does the scheduler rank the nodes it found feasible for a pod?",
         [("pkg/scheduler/schedule_one.go", "func prioritizeNodes("),
          ("pkg/scheduler/schedule_one.go", "func (sched *Scheduler) schedulingAlgorithm(")]),
        ("Where is a pod rejected for not fitting the node's resources?",
         [("pkg/scheduler/framework/plugins/noderesources/fit.go", "func (f *Fit) Filter("),
          ("pkg/scheduler/framework/plugins/noderesources/fit.go", "func Fits(pod *v1.Pod")]),
    ],
    "guava": [
        ("Where is an index checked against a collection's size before it is used?",
         [("guava/src/com/google/common/base/Preconditions.java", "public static int checkElementIndex(int index, int size) {"),
          ("guava/src/com/google/common/base/Preconditions.java", "public static int checkPositionIndex(int index, int size) {")]),
        ("Where does an equivalence decide that two values are the same?",
         [("guava/src/com/google/common/base/Equivalence.java", "public final boolean equivalent("),
          ("guava/src/com/google/common/base/Equivalence.java", "protected abstract boolean doEquivalent(")]),
    ],
    "next.js": [
        ("Where is a cached page revalidated after its window expires?",
         [("packages/next/src/server/lib/incremental-cache/index.ts", "export class IncrementalCache"),
          ("packages/next/src/server/lib/incremental-cache/index.ts", "async revalidateTag")]),
        ("Where does the server decide which handler serves an incoming request path?",
         [("packages/next/src/server/lib/router-server.ts", "const requestHandlerInner: WorkerRequestHandler"),
          ("packages/next/src/server/base-server.ts", "public async handleRequest(")]),
    ],
}

NEGATIVE = {
    "tokio": ("Where is the WebSocket frame decoder that handles continuation frames?", "websocket"),
    "django": ("Where is the GraphQL schema resolver for a model field?", "graphql"),
    "kubernetes": ("Where is the GraphQL resolver for a pod query?", "graphql"),
    "next.js": ("Where is the WebSocket frame decoder for the app router?", "websocket"),
    "guava": ("Where is the SOAP envelope parsed?", "soap"),
}


def semantic_cases(repo, snapshot, language):
    cases = []
    for index, (request, labels) in enumerate(SEMANTIC.get(repo, []), 1):
        resolved = [(path, resolve(snapshot, path, anchor), "definition") for path, anchor in labels]
        cases.append(Case(f"{repo}-behaviour-{index}", "behaviour", request, resolved, repo,
                          note=f"{len(resolved)} implementation sites"))
    if repo in NEGATIVE:
        request, term = NEGATIVE[repo]
        present = sum(term in text.casefold() for path in snapshot.files for text in snapshot.lines(path))
        if present:
            for fallback in ("cobol", "soap", "protobuf", "graphql", "websocket"):
                if sum(fallback in text.casefold() for path in snapshot.files
                       for text in snapshot.lines(path)) == 0:
                    request = f"Where is the {fallback.upper() if fallback in ('soap', 'cobol') else fallback} interface implemented?"
                    term = fallback
                    present = 0
                    break
        if present:
            raise AssertionError(f"{repo}: no absent term available for the negative case")
        cases.append(Case(f"{repo}-negative", "negative", request, [], repo, negative=True,
                          note=f"{term!r} appears 0 times in the scope"))
    return cases


# ----------------------------------------------------------------------- arms

def block_end(lines, line, language):
    if language == "python":
        head = lines[line - 1]
        indent = len(head) - len(head.lstrip())
        end = line
        for number in range(line + 1, min(line + 40, len(lines)) + 1):
            text = lines[number - 1]
            if text.strip() and (len(text) - len(text.lstrip())) <= indent and number > line:
                break
            end = number
        return min(end, line + 12)
    depth, end = 0, line
    for number in range(line, min(line + 60, len(lines)) + 1):
        text = lines[number - 1]
        depth += text.count("{") - text.count("}")
        end = number
        if depth <= 0 and number > line:
            break
    return min(end, line + 12)


def grep_arm(snapshot, request, language, budget, count):
    """An agent with ripgrep: matching lines ranked by how many words they carry,
    then the block a reader would open. Same words, same scope, same budget."""
    terms = generator.words(request)
    if not terms:
        return dict(packet="", entries=[], tokens=0, hits=0, truncated=False)
    roots = sorted({p.split("/")[0] for p in snapshot.files})
    command = ["rg", "-n", "--no-heading", "-i", "--no-messages"]
    for term in terms:
        command.extend(["-e", term])
    command.extend(["--"] + [str(Path(snapshot.root) / root) for root in roots])
    out = subprocess.run(command, capture_output=True, text=True, timeout=300).stdout
    prefix = str(Path(snapshot.root).resolve()) + "/"
    rows = []
    for row in out.splitlines():
        path, _, rest = row.partition(":")
        number, _, text = rest.partition(":")
        path = path.replace(prefix, "")
        if path not in snapshot.files or not number.isdigit():
            continue
        rows.append((path, int(number), text))
    # A rare word says more than a common one: "maskCombine" appears on five lines and
    # "defined" on hundreds, so a line that carries the rare word outranks a line that
    # carries the common one. This is what a person does when they scan grep output.
    document_frequency = {term: sum(1 for _, _, text in rows if term.casefold() in text.casefold())
                          for term in terms}
    hits = []
    for path, number, text in rows:
        folded = text.casefold()
        matched = [term for term in terms if term.casefold() in folded]
        coverage = len(matched)
        rarity = sum(1.0 / document_frequency[term] for term in matched if document_frequency[term])
        definition = re.search(r"(?:class|def|function|const|let|var|fn|func|interface|enum|record|struct|trait)"
                               r"\s+([A-Za-z_$][\w$]*)", text)
        if definition and any(definition.group(1).casefold() == term.casefold() for term in terms):
            coverage += 2
        hits.append((-coverage, -round(rarity, 6), path, number))
    hits.sort()
    header = [f"{snapshot.repository}@{snapshot.sha}"]
    entries, per_file, truncated = [], {}, False
    for _, _, path, number in hits:
        if per_file.get(path, 0) >= 3:
            continue
        lines = snapshot.lines(path)
        end = block_end(lines, number, language)
        text = "\n".join(f"{path}:{n}: {lines[n - 1]}" for n in range(number, end + 1))
        entry = dict(path=path, start=number, end=end, text=text)
        entries.append(entry)
        if count("\n".join(header + [e["text"] for e in entries])) > budget:
            entries.pop()
            truncated = True
            continue
        per_file[path] = per_file.get(path, 0) + 1
    packet = "\n".join(header + [e["text"] for e in entries])
    return dict(packet=packet, entries=entries, tokens=count(packet), hits=len(hits), truncated=truncated)


def map_arm(session, request, budget, count):
    result = session.map(request, budget=budget)
    return dict(packet=result["packet"], entries=result["entries"], tokens=result["tokens"],
                hits=result.get("candidates", 0), truncated=result.get("truncated", False),
                fallbacks=result.get("fallbacks", []), sha=result.get("packet_sha256"))


# -------------------------------------------------------------------- scoring

def score(arm, labels):
    def covers(entry, label):
        return entry["path"] == label["path"] and entry["start"] <= label["line"] <= entry["end"]

    found = [label for label in labels if any(covers(e, label) for e in arm["entries"])]
    label_files = {label["path"] for label in labels}
    found_files = label_files & {entry["path"] for entry in arm["entries"]}
    first = None
    for rank, entry in enumerate(arm["entries"], 1):
        if any(covers(entry, label) for label in labels):
            first = rank
            break
    noise = sum(1 for e in arm["entries"] if not any(covers(e, l) for l in labels))
    return dict(found=len(found), expected=len(labels),
                files_found=len(found_files), files_expected=len(label_files),
                recall=round(len(found) / len(labels), 3) if labels else None,
                tokens=arm["tokens"], first_rank=first,
                top1=bool(arm["entries"]) and any(covers(arm["entries"][0], l) for l in labels),
                noise=noise, entries=len(arm["entries"]),
                abstained=not arm["entries"], truncated=arm.get("truncated", False))


def run_retrieval(repo, config, out, results):
    root = Path(config["path"])
    revision = git(root, "rev-parse", "HEAD").strip()
    language = config["language"]
    if config["scope"]:
        paths = scoped(root, revision, config["scope"])
        scope_kind = "caller-scope"
    else:
        paths = discover_paths(root, revision)
        scope_kind = "default"
    ceiling = int(config.get("max_total_mb", 8) * 1024 * 1024)
    scope = Scope(f"genesis-nexus/{repo}" if repo == "next.js" else repo, revision, paths, root=str(root),
                  max_total=ceiling)
    started = time.time()
    source = Source(scope)
    cases = mechanical_cases(repo, source, language) + semantic_cases(repo, source, language)
    count, unit = token_counter(CACHE)
    from codecontext.service import Session
    session = Session(source, out / "state" / repo, budget=600, count_tokens=count)
    build_seconds = time.time() - started
    index_started = time.time()
    index_path = session.index_path
    index_seconds = time.time() - index_started
    index_bytes = index_path.stat().st_size
    record = dict(repo=repo, revision=revision, language=language, scope=scope_kind,
                  scope_files=len(source.files), index_seconds=round(index_seconds, 2),
                  index_mb=round(index_bytes / 1e6, 2), setup_seconds=round(build_seconds, 2),
                  cases=[c.as_dict() for c in cases], results=[])
    for case in cases:
        labels = [dict(path=p, line=l, role=r) for p, l, r in case.labels]
        row = dict(case=case.id, family=case.family, request=case.request, arms={})
        for budget in BUDGETS:
            mapped = map_arm(session, case.request, budget, count)
            grepped = grep_arm(source, case.request, language, budget, count)
            row["arms"][f"map@{budget}"] = score(mapped, labels)
            row["arms"][f"grep@{budget}"] = score(grepped, labels)
            if budget == 600:
                row["packets"] = dict(map=mapped["packet"][:3000], grep=grepped["packet"][:3000],
                                      map_hits=mapped["hits"], grep_hits=grepped["hits"])
        record["results"].append(row)
        print(f"  {case.id:44s} " + " ".join(
            f"{arm.split('@')[0]}{budget}={row['arms'][f'{arm}@{budget}']['found']}/"
            f"{row['arms'][f'{arm}@{budget}']['expected']}"
            for budget in BUDGETS for arm in ("map", "grep")), flush=True)
    # determinism: the same request twice must produce the same bytes
    probe = cases[len(cases) // 2].request
    first, second = map_arm(session, probe, 600, count), map_arm(session, probe, 600, count)
    record["deterministic"] = first["sha"] == second["sha"] and first["sha"] is not None
    # the MCP tools, against the repository rather than against the map
    record["mcp"] = mcp_probe(session, unit, source, language, cases)
    session.close()
    results["repos"][repo] = record
    print(f"{repo}: {len(source.files)} files, index {index_seconds:.1f}s "
          f"{index_bytes/1e6:.1f}MB, {len(cases)} cases", flush=True)


def mcp_probe(session, unit, source, language, cases):
    """Each tool against the repository's own answer, on the symbols the cases use."""
    pattern = DEFINITION[language]
    defs = {}
    for path in sorted(source.files):
        for number, text in enumerate(source.lines(path), 1):
            match = pattern.match(text)
            if match and (match.group(1) or match.lastindex):
                name = match.group(1) or match.group(match.lastindex)
                defs.setdefault(name, []).append((path, number))
    probe = [c for c in cases if c.family == "definition"][:4]
    out = dict(scope_info=mcp.call_tool(session, unit, "scope_info", {}), definition=[], callers=[],
               tests_reaching=[], files=None)
    for case in probe:
        name = case.id.rsplit("-", 1)[-1]
        expected = defs.get(name, [])
        answer = mcp.call_tool(session, unit, "definition", {"symbol": name})
        rows = answer.get("locations") or []
        exact = any(r.get("path") == p and r.get("line") == l for r in rows for p, l in expected)
        out["definition"].append(dict(symbol=name, expected=len(expected), returned=len(rows),
                                      exact=exact, answer=rows[:3]))
        calls = mcp.call_tool(session, unit, "callers", {"symbol": name})
        call_rows = calls.get("locations") or []
        sites = {(p, n) for p in source.files for n, text in enumerate(source.lines(p), 1)
                 if re.search(r"\b" + re.escape(name) + r"\s*\(", text)} - set(expected)
        hit = sum(1 for r in call_rows if (r.get("path"), r.get("line")) in sites)
        out["callers"].append(dict(symbol=name, expected=len(sites), returned=len(call_rows),
                                   correct=hit))
        reach = mcp.call_tool(session, unit, "tests_reaching", {"symbol": name})
        reach_rows = reach.get("locations") or []
        test_files = {p for p in source.files if is_test(p, language) and
                      any(name in text for text in source.lines(p))}
        out["tests_reaching"].append(dict(symbol=name, expected=len(test_files), returned=len(reach_rows),
                                          correct_files=len({r.get("path") for r in reach_rows} & test_files)))
    files = mcp.call_tool(session, unit, "files", {})
    out["files"] = dict(returned=len(files.get("files", [])), scoped=len(source.files))
    return out


def run_scale(repo, config, out, results):
    """The default scope on a large repository: what a user gets before --scope."""
    root = Path(config["path"])
    revision = git(root, "rev-parse", "HEAD").strip()
    paths = discover_paths(root, revision)
    listing = git(root, "ls-tree", "-r", "-l", "--full-tree", revision)
    tracked, tracked_bytes = 0, 0
    for row in listing.splitlines():
        meta, _, name = row.partition("\t")
        mode, kind, blob, size = meta.split()
        if kind == "blob" and mode in ("100644", "100755"):
            tracked += 1
            tracked_bytes += int(size)
    scope = Scope(repo, revision, paths, root=str(root))
    source = Source(scope)
    scoped_bytes = sum(size for _, size in source.files.values())
    count, unit = token_counter(CACHE)
    from codecontext.service import Session
    session = Session(source, out / "state" / f"scale-{repo}", budget=600, count_tokens=count)
    started = time.time()
    session.index_path
    index_seconds = time.time() - started
    # a question about the main source tree, which the default scope may not reach
    probes = []
    for case in mechanical_cases(repo, source, config["language"])[:3]:
        arm = map_arm(session, case.request, 600, count)
        probes.append(dict(case=case.id, request=case.request, found=score(arm, case.as_dict()["labels"])["found"],
                           expected=len(case.labels), entries=len(arm["entries"]),
                           tokens=arm["tokens"]))
    record = dict(repo=repo, revision=revision, tracked_files=tracked,
                  tracked_mb=round(tracked_bytes / 1e6, 1), scope_files=len(paths),
                  scope_mb=round(scoped_bytes / 1e6, 2),
                  coverage=round(len(paths) / tracked, 3), last_path=paths[-1] if paths else None,
                  index_seconds=round(index_seconds, 2), unit=unit, probes=probes,
                  cap=dict(files=4000, bytes_mb=8.0))
    session.close()
    results["scale"][repo] = record
    print(f"{repo}: scope {len(paths)}/{tracked} files ({record['coverage']:.1%}), "
          f"{record['scope_mb']}MB, index {index_seconds:.1f}s, last {record['last_path']}", flush=True)


def cap_probe(out, results):
    """The 8 MB ceiling on a scope a caller asks for by name."""
    root = Path("/tmp/repos/kubernetes")
    revision = git(root, "rev-parse", "HEAD").strip()
    paths = scoped(root, revision, ("pkg",))
    scope = Scope("kubernetes", revision, paths, root=str(root))
    try:
        Source(scope)
        outcome = dict(refused=False, files=len(paths))
    except ValueError as error:
        outcome = dict(refused=True, files=len(paths), error=str(error))
    results["cap"] = outcome
    print(f"pkg/ scope ({len(paths)} files): {outcome}", flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("/tmp/heavy"))
    parser.add_argument("--only", default="all", choices=("all", "scale", "retrieval"))
    parser.add_argument("--repos", default="tokio,django,kubernetes,next.js,guava")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    try:
        download_vocabulary(CACHE)
    except Exception as error:  # offline: the run falls back to UTF-8 bytes
        print(f"tokenizer vocabulary unavailable ({error}); counting UTF-8 bytes", flush=True)
    wanted = [r for r in args.repos.split(",") if r in REPOS]
    results = dict(scale={}, repos={}, cap=None)
    if args.only in ("all", "scale"):
        for repo in wanted:
            run_scale(repo, REPOS[repo], args.out, results)
        cap_probe(args.out, results)
    if args.only in ("all", "retrieval"):
        for repo in wanted:
            if REPOS[repo]["scope"] is None and repo not in ("tokio",):
                continue
            run_retrieval(repo, REPOS[repo], args.out, results)
    (args.out / "heavy.json").write_text(json.dumps(results, indent=2))
    print(f"\nwrote {args.out/'heavy.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
