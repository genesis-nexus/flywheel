# Offline repository build fixture

Run `python3 tests/build_fixture.py` with Python 3.12 and Git. The fixture uses only local files, the Python standard library and Git. To create a reusable disposable checkout, run the following command from the project root with an empty or new directory.

```sh
python3 tests/fixtures/repository-builds/fixture.py /tmp/calendar-fixture
```

The command prints the repository name, base SHA, fixed SHA and SHA-256 digest of the regression patch. The checkout starts on `main`. The fixed commit is available on `fixture/fixed`. The fixture pins the author, dates, file mode, line endings and commit messages for its SHA-1 history. Both revisions use the same interpreter, the standard library and fixed calendar dates. No dependency installation is needed.

| Input or switch | Behavior |
| --- | --- |
| `jira_profile()` and `jira_pages()` | One page per simulated pull. The first two observations of CAL-7 are identical. The third changes its description and updated timestamp. The profile supplies a connection, selection, repository members and reviewer for the normal Jira intake adapter. |
| `create_repository(path)` | Returns the same manifest as the CLI. Refuses a nonempty destination. |
| `regression.patch` | Apply on a fresh checkout of either SHA, then run `python3 -E -s -B test_weekend.py`. Friday through Monday (exclusive) counts two days on base and one on fixed. |
| `known-fix.patch` | Changes production code only. The fixture applies this to produce the fixed commit. The regression patch stays outside both commits. |
| `HostedGit(base_sha, drop_once={"branch_push", "draft_pr"})` | Accept the effect, then raise `TimeoutError` once per selected effect. Reconnect to the same fixture object and call `observe_branch` or `lookup_pr`. Its push count and PR list expose the external effects. |
| `HostedGit(base_sha, delay={"branch_push", "draft_pr"})` | Hold receipts even though the effects are visible. `release()` drains them in order. |
| `inject_conflicting_head(ref, sha)` | Simulate another writer. A push expecting a different prior head returns conflict and preserves the observed branch. PR lookup checks operation, repository, both refs and both SHAs. |
| `ProviderUsage(operation, total_cents=24)` | Usage lookup is initially unavailable. Set `available = True` to return the same final report on every lookup for that operation. |

Git history and regression execution are real local operations. Hosted Git publication and provider usage are in-memory doubles with synthetic data. Keep the provider object alive across simulated client disconnects. The doubles return fixture observations for the adapter to translate into its versioned receipts.
