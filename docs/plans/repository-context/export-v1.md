# Repository context export v1

`benchmarks.repository_context.graph.export_graph(snapshot)` is the common SQLite and HelixDB input. The canonical UTF-8 JSON uses sorted keys, compact separators and literal Unicode. The CLI emits this value followed by a newline. The generation is the lowercase SHA-256 of the canonical identity bytes, excluding the newline. [CAL-7 golden export](../../../tests/fixtures/repository-context/cal7-v1.json)

| Key | Meaning and order |
| --- | --- |
| `identity` | Format, extractor revision, Python parser cache tag, owner, logical repository, full Git commit and policy digest. The policy digest binds the sorted unique grant paths, file/snapshot byte limits and regular UTF-8 reader revision. |
| `files` | Admitted nonempty text files ordered by path, with their Git blob ID. |
| `nodes` | Ordered by ID. Each has kind, path, qualified name and inclusive one-based line range. The file ID is its URL-quoted path plus `#`. A function or class appends its qualified name. A field uses `Class.@field`; a constructor parameter uses `Class.__init__:parameter`. |
| `edges` | Unique tuples ordered by source ID, kind, destination ID, witness path and witness line. Relations are `defines`, `imports`, `calls`, `invokes_field`, `binds_parameter` and `defaults_to`. Both endpoints resolve to nodes within the same generation. |
| `lexical` | Nonblank source lines in path and line order, each with path, line number and original text. Treat this export as private source within the grant’s audience. |

Python extraction covers module-level classes/functions and their immediate methods, resolvable module-level imports and a named constructor-default callback assigned to an instance field. Edges describe static evidence. Dynamic dispatch, arbitrary alias analysis and runtime test coverage are outside this extractor. Other text formats and unparseable Python retain lexical records. File, scope, policy or extractor changes require a new generation. Future adapters should compare the canonical export and packet contents using the same snapshot and scorer.

## Exercise a local checkout

From the repository root, create a trusted local profile for a commit you have checked out. The profile binds a private mirror to its allowed owner, repository, SHA and exact paths. The inspection utility is for offline use by the profile owner. A production caller supplies a separately authenticated owner and admitted assignment when opening a Snapshot.

```sh
python - <<'PY'
import json, subprocess
from pathlib import Path
sha = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
grant = dict(owner="local-review", repository="genesis-nexus/flywheel", sha=sha,
             paths=["AGENTS.md", "runtime/native-build/broker.py", "runtime/native-build/supervisor.py"])
Path("/tmp/rc02-profile.json").write_text(json.dumps(dict(mirror=str(Path.cwd()), grant=grant)))
PY
python -m benchmarks.repository_context.inspect /tmp/rc02-profile.json export > /tmp/rc02-graph.json
python -m benchmarks.repository_context.inspect /tmp/rc02-profile.json index /tmp/rc02-gen.sqlite
python -m benchmarks.repository_context.inspect /tmp/rc02-profile.json query B "broker patch"
python -m benchmarks.repository_context.inspect /tmp/rc02-profile.json query C "broker patch" --symbol Supervisor.work --database /tmp/rc02-gen.sqlite
```

Use a fresh index path for a different identity. One complete transaction builds a private temporary SQLite file and an exclusive hard link publishes it on the same filesystem. Existing generations must match before reuse. Readers open a completed file read-only. A missing index selects B and emits a fallback reason; an existing mismatched generation raises an error. The cache directory belongs to the trusted broker.

B reads the reviewed map when admitted, followed by ranked text excerpts. C seeds from an explicit qualified name or the best lexical hit and retrieves bounded related evidence. Both pass the identical canonical packet renderer. It includes repository, SHA, map and cited excerpts. The recording fixture budgets up to 2,000 UTF-8 bytes of packet content as a conservative ceiling for byte-level tokenizers. For a designated model, pass its exact token counter. The trace records units, packet digest, citations, truncation, generation and any fallback. Provider input accounting still covers the entire model request.
