# Code context for your repository

`codecontext` reads a repository at one commit and prints a short list of where to
start: the definitions, callers, routes and tests a task actually touches, each
line tied to a file and a line number. An agent can read that list before its first
search instead of grepping the tree. It uses no model and no network: the same
repository, commit and question always produce the same output. It runs on the
Python standard library and `git`.

**It works standalone today.** It is not wired into Flywheel's own runs, so
installing it changes nothing about how Flywheel behaves.

## Quickstart

From a clean shell, in three lines. The only thing to change is the path to your
repository.

```sh
pip install "git+https://github.com/genesis-nexus/flywheel@feat/codecontext-standalone-package"
cd /path/to/your/repo
codecontext map --request "where is a parameter value converted by its type"
```

The branch in that first line is the pull request branch while the package is under
review; once it is merged, the same line becomes `pip install codecontext-map`.

That prints, on a clone of `pallets/click`, exactly this:

```text
qs-click@656c391b60c93f2cb052967f7e9c66a8d678900d
definition src/click/core.py:3093     def type_cast_value(self, ctx: Context, value: t.Any) -> t.Any:
        """Convert and validate a value against the parameter's
        :attr:`type`, :attr:`multiple`, and :attr:`nargs`.
        """
definition src/click/types.py:65 class ParamType(t.Generic[_ValueT_co, _InputT_contra], abc.ABC):
    """Represents the type of a parameter. Validates and converts values
    from the command line or Python into the correct type.
definition src/click/types.py:242 class CompositeParamType(ParamType[_ValueT_co]):
```

For comparison, `grep -rn "converted" src/click/*.py | head -6` on the same
checkout returns six lines of docstring prose, none of which is the method that
does the converting. That is the difference the tool is for: a definition and the
type it validates against, rather than every line that mentions the word.

The first line is the repository and the exact commit the answer came from. Every
line after it starts with what the excerpt is, then the file and line number.

That is the whole setup. Everything below is optional.

## What you get by default

- **The scope is every tracked file.** `codecontext` asks `git` for the files at the
  chosen commit and leaves out what should not be a first answer: `vendor/`,
  `third_party/`, `node_modules/`, `generated/`, `_pb2.py`, `.pb.go`, binaries,
  archives and files over 256 KB. Shipped bundles such as `app.min.js` stay
  readable but never lead the list.
- **The revision is `HEAD`.** Pass `--rev <sha>` to pin a different commit.
- **The budget is 600 tokens**, counted in model tokens when the `[tokens]` extra is
  installed and in UTF-8 bytes otherwise. `--budget` changes it.

## Install

From this repository, either way works:

```sh
pip install "git+https://github.com/genesis-nexus/flywheel@feat/codecontext-standalone-package"  # a normal install
pip install -e .                                                        # editable, from a checkout
pip install dist/codecontext_map-0.1.0-py3-none-any.whl                 # a built wheel
```

Requirements: Python 3.10 or newer, and `git` on the path. Nothing else.

## Commands

```sh
codecontext map     --request "add a 14-day reporting window to Metrics"   # the map
codecontext index                                                         # build the index only
codecontext scope                                                         # what the scope contains
codecontext serve                                                         # the MCP server
```

Useful flags, all optional:

| Flag | Default | What it does |
|---|---|---|
| `--repo PATH` | `.` | the repository to read |
| `--rev SHA` | `HEAD` | the commit to answer from |
| `--scope FILE` | tracked files | replace the default with your own list, one path per line |
| `--path PATH` | — | add one path; repeatable |
| `--budget N` | `600` | ceiling for the whole map |
| `--state DIR` | `~/.cache/codecontext` | where the index and any graph live |
| `--json` | off | print citations, token count, unit and fallbacks |

`--scope` is the escape hatch. Use it when the default is too wide (a monorepo
where you only care about one package) or too narrow (a path the policy left out,
such as something under `generated/` that you genuinely want):

```sh
git ls-files packages/core services/reporting > scope.txt
codecontext map --repo . --scope scope.txt --request "where is the range math"
```

## Connect it to an agent

`codecontext-mcp` speaks MCP over stdio. Point any MCP client at it:

```json
{
  "mcpServers": {
    "codecontext": {
      "command": "codecontext-mcp",
      "args": ["--repo", "/path/to/your/repo"]
    }
  }
}
```

It offers seven read-only tools and nothing else:

| Tool | Arguments | Returns |
|---|---|---|
| `scope_info` | none | repository, revision, file count, budget, unit, graph state |
| `context_map` | `request`, optional `budget_tokens`, `symbols`, `phrases` | the map, its citations, token count and fallbacks |
| `definition` | `symbol` | where the symbol is defined |
| `callers` | `symbol` | who calls it |
| `callees` | `symbol` | what it calls |
| `tests_reaching` | `symbol` | tests that mention it |
| `files` | optional `prefix` | the files in scope |

The server is fixed to the repository and commit it was started with. No tool
accepts a path, a repository root or a raw query, and nothing writes.

## Extras

```sh
pip install "codecontext-map[tokens]"   # tiktoken==0.12.0
pip install "codecontext-map[graph]"    # code-graph-rag[treesitter-full]==0.7.294
pip install "codecontext-map[all]"
```

| Without | Still works | Changes |
|---|---|---|
| `[tokens]` | everything | budgets are counted in UTF-8 bytes instead of model tokens, and `--json` reports `"unit": "utf8_bytes"`. Nothing is downloaded. |
| `[graph]` | everything | relationships outside Python come from the text index only, so a TypeScript caller of a Python handler may be missed. `scope_info` reports the graph as unavailable and why. |
| `git` | nothing | the tool cannot read a repository at a commit at all. There is no working-tree fallback, by design. |

## Troubleshooting

**`ValueError: /path is not a git checkout`** — `codecontext` reads files through
`git`, not from disk. Run it inside a clone, or point `--repo` at one.

**`FileNotFoundError: git`** — install `git`. On a slim container image that is
usually the missing piece.

**`sqlite3.OperationalError: no such module: fts5`** — your Python was built
without SQLite's full-text search. Use a standard CPython build (python.org or your
distribution's `python3` package); the module cannot be added from Python.

**The map is empty** — nothing in scope matched strongly enough to be worth
delivering. Try different words, name the file with `--path`, or raise `--budget`.
An empty map is deliberate: the tool never pads.

**The map leads with documentation or a test** — it does when the request's own
words appear there. Ask about the behaviour rather than the word ("where is a
parameter value converted by its type", not "where is the prompt helper"), or add
`--path src/` to keep the scope on implementation. Tests and docs are still shown
when you ask about tests or docs.

**`"truncated": true` in `--json`** — the budget ran out before every candidate
fitted. Raise `--budget`, or narrow the request.

**`"fallbacks": ["stale_index"]`** — the index on disk was built from a different
commit than the one you asked about, so it was refused and the answer came from
text search. Delete the index and rebuild it:

```sh
rm -rf ~/.cache/codecontext
codecontext index
```

**`ValueError: Scoped source exceeds the size limit`** — the files you scoped add up
to more than 8 MB. Use `--scope` to narrow the list.

**`PermissionError: <path> is outside this scope`** — a file you asked about is not
in the scope. Add it with `--path`, or leave `--scope` off to use the tracked files.

**The first line shows a directory name you do not like** — pass
`--repository owner/name`; it only changes the label on the first line.
