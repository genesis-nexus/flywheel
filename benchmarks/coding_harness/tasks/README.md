# Coding harness tasks

Each folder is one task: `task.json` (the brief the agent sees), `repo/` (the starting checkout), `solution/` (the
reference, overlaid on `repo/`) and `check/` (the hidden check, run from the candidate checkout in the verifier image).
`python -m benchmarks.coding_harness check-tasks` proves the check fails on `repo/` and passes with `solution/`. See
`../README.md` ("Add a task") for the layout rules.

## Tasks from this repository's history

These four are cut from real fixes in this repository. `repo/` is the pre-fix code at the parent of the listed commit,
taken with `git show <commit>^:<path>`: the module under change plus the in-repo modules it imports, unmodified.
`solution/` is the same files at the commit itself. Each check is derived from the test that the commit (or its
follow-up) added. It drives the code through the interface a caller uses and does not rely on new names the fix
introduced. Everything runs on the standard library in `python:3.12-slim-bookworm`, with no network.

| Task | Cut from | Slice (`repo/`) | Reference patch | What the hidden check asserts |
| --- | --- | --- | --- | --- |
| `dashboard-containment` | `35d77a2` (dashboard: contain every read to `--results`, escape listing names) | `benchmarks/coding_harness/dashboard/{serve.py,index.html,__init__.py}`, `benchmarks/__init__.py`, `benchmarks/coding_harness/__init__.py`, `tests/results_dashboard.py` | `serve.py` and `tests/results_dashboard.py` at `35d77a2`, about 9.5 KB | Over real HTTP on loopback: `/api/data` leaks nothing through symlinks out of the results directory; `/raw/` refuses `..`, `%2e%2e` and symlink escapes and hides credential files; listings escape hostile names; every listing link opens the file it names (`&`, `<`, `#`, spaces); ordinary sets and files still work. |
| `guest-stuck-calls` | `701bdcf` (harness guest: threaded daemon server, non-blocking ACP writes, bounded chunk reads, one-shot ACP approvals) | `runner/harness_guest.py` (stand-alone script, standard library only) | `runner/harness_guest.py` at `701bdcf`, about 6.9 KB | The guest, run as `python3 -I -c`, emits a `timed_out` result promptly when the host never answers a completion (subscription mode) or the upstream never replies (direct mode); an ACP request to an agent that never reads stdin raises `TimeoutError` at its deadline; chunk sizes `-1`, 16 MiB and 2 MiB + 1 get HTTP 400 without the guest reading the chunk, while a well-formed chunked body is not refused; the permission policy grants only `allow_once`, never `allow_always`. |
| `intake-pause-switch` | `5547040` (pause switch the intake dispatcher honours), plus the location pin from `38bf98e` | `intake/{__init__,service,store,board,files,providers,pull_requests,connections,github_repositories}.py`, `runner/{publisher,sessions,extensions}.py`, `enterprise/policy.py`, `runtime/private_files.py`, `db/schema.sql` | `intake/service.py` at `5547040`, about 1.2 KB | With two launches queued from a CSV upload and a loopback fake hub: dispatch launches both; with `FLYWHEEL_PAUSE=1` or `<checkout>/.flywheel/PAUSE`, dispatch sends nothing, logs exactly one warning per pass and leaves the queue unchanged; a `.flywheel/PAUSE` in the working directory does not pause; clearing either switch resumes. |
| `publisher-usage-rows` | `2b33a84` (publisher: skip malformed or non-object usage telemetry rows) | `runner/{publisher,sessions}.py`, `intake/{__init__,store,providers,pull_requests,github_repositories}.py`, `enterprise/policy.py` | `runner/publisher.py` at `2b33a84`, about 0.7 KB | On a real `hermes_activity` table opened through `intake.store.db`, usage gathering ignores payloads that are not JSON or not objects (`not json`, `null`, `[1]`, `12`, `"input"`, empty) and still totals valid rows for the approved attempt only. The draft PR body carries those totals. |

Notes on the slices:

- `db/shared.py` (the PostgreSQL path, which needs `psycopg`) is left out of both intake/publisher slices. `intake.store.db`
  imports it only when `FLYWHEEL_ORCHESTRATION_DSN` is set. Without it, the default SQLite path the checks use runs.
- `intake/files.py` imports `openpyxl`, `xlrd`, `docx`, `fitz` and `PIL` lazily, only for spreadsheet, document and image
  uploads. The pause check uploads CSV, which uses the standard library. `tests/intake_sources.py` is not shipped, because
  one of its tests needs those packages and could not run in the verifier image.
- `dashboard-containment` covers the `serve.py` half of `35d77a2`. The same commit also fixed two dashboard UI details in
  `index.html` (grouping by repeat, and the set name in the detail view). Those need a browser to check, so they are not
  part of this task, and `index.html` stays at its pre-fix state.
- `guest-stuck-calls` covers the `runner/harness_guest.py` half of `701bdcf`. The `runner/harnesses.py` and
  `runner/hermes_coding.py` parts of that commit are separate fixes and are not part of the task.

How substantial each task is:

- `dashboard-containment` and `guest-stuck-calls` are substantial. Each covers several distinct defects, and the agent
  has to work out the mechanism itself (resolving symlinks and decoding paths; threading, deadlines and non-blocking writes).
- `intake-pause-switch` is a small feature in a large module. Most of the work is finding the dispatch loop and
  placing the check so that queued launches survive.
- `publisher-usage-rows` is thin: the real fix is five lines in one function. It is kept because it is a genuine
  robustness bug with a test in the repo, and the slice is honest. A stronger replacement would improve the set.

Considered and dropped: `50e6ad4` and `a978df7` (`runner/harnesses.py` config shapes for hermes ACP and opencode 1.19.6).
The right answer is an external tool's config schema, which a brief cannot state without giving away the patch.
`a756d6d` (draft PR body) is a larger feature whose test pins an exact body text, so the brief would have to dictate it
verbatim. `2f0d51b` (effective criteria field) is a sound one-line bug, but it overlaps the pause task's intake slice.

## Starter tasks

Small, self-contained Python functions. They are useful as a smoke test of the harness plumbing, not as a ranking signal.

| Task | What the agent does |
| --- | --- |
| `slugify` | Make `slugify` fold accents, collapse separators and honour `max_length`. |
| `intervals` | Fix `merge_intervals`. |
| `paginate` | Fix 1-based pagination helpers. |
| `duration` | Implement `parse_duration`. |
