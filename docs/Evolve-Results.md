# Flywheel evolution pilot results

The strongest result was a smaller allocation footprint for `codecontext.window` on long, lowercase ASCII lists of matching terms. **Only that candidate merits code review from this pilot.** Keep the current test suite, skill, memory policy and review prompt in place pending broader evidence.

The comparison measures novelty as a useful improvement beyond the original implementation and a relevant baseline on held-out cases. A distinct text or syntax hash alone is insufficient. These experiments do not establish research priority or the advantage of a particular optimizer in general.

| Workflow | Confirmation result | Decision |
| --- | --- | --- |
| Test hardening | Blind first suite and selected suite each killed 3 of 3 held-out mutants. The historical check was invalid. | Withheld. The required gain was 10 percentage points plus a newly caught real regression. |
| Performance | Peak traced Python allocations fell from 17,005 to 717 bytes. The first agent attempt used 4,977 bytes. | Passed the allocation gate. The separate timing experiment fell below its noise-adjusted threshold. |
| Repository skill | On two later tasks with two repeats, no guidance, the human baseline and the revised skill each solved 0 of 4 attempts. | Withheld. No solve-rate gain and no measurable cost per solve. |
| Memory retrieval | Recall rose from 0.50 to 1.00 over tuned weights on two synthetic later runs. | Withheld. The replay does not show a real agent benefit. |
| PR review | Both rubrics matched 4 of 4 labeled defects with 5 comments. Both matched 1 of 2 comments on the historical change. | Withheld. Historical recall gain was zero. Historical precision was 50%, below 70%. |

## Evidence and limitations

The source base was `release/2` at `b888fb049d558978de3242cecd7f69b7c06c04ed`. The verifier ran on local Linux arm64 containers using a pinned Python 3.12 image. Generated code was checked inside disposable guests. These pilots used recorded proposals, independently elicited agent responses and controlled integration fixtures. The local worker had no configured ChatGPT seat pool for an end-to-end metered search. Agent pilots therefore have no attributed token figures. No live resource, memory policy or code patch was installed.

**Task bank.** The scan covered 200 non-merge commits touching Python. Twenty-three commits produced a failing assertion before the source fix and passed after it. One earlier task shared a source or test path with the held-out group. The usable split was 16 training and 6 held out, short of the requested 40-task experiment. Commit-level fixes can include feature changes. Automated review labels are leads for inspection. They were excluded from the blinded rubric pilot in favor of a verified historical excerpt.

**Test hardening.** A deliberately narrow replay with handwritten proposals went from 0/3 to 3/3 mutants and caught the Windows path regression fixed in `345e44b`. That demonstrates the positive path. In the independent comparison, the first agent saw only the historical module and the smoke suite. Its 17 assertions already killed 4/4 training mutants. The second proposal added one case, tied on training and lost the runtime tiebreak. The first proposal remained the leader. A separate diagnostic check of the second proposal also killed 3/3 held-out mutants. Both depended on a helper absent before the historical fix. The verifier correctly refused to treat the resulting test error as a detected regression.

**Performance.** The [recorded proposals](../examples/evolve/performance/profiled.json) remove the list of match positions, then avoid copying lowercase ASCII inputs. The follow-up saw training profile counts. On 12 new timed workload inputs plus 6 additional equivalence inputs, the allocation ratio was 23.72× against the original and 6.94× against the first proposal. All three allocation repeats gave the same peak. A second CLI run produced an identical patch. It passed the standard patch rubric, an application check, all 11 code-context tests and 5,000 additional comparisons covering Unicode, iterators and boundaries. The script measures peak Python allocations per batch, not process RSS. Mixed-case and Unicode-heavy workloads can behave differently.

A separate time-based experiment on a different workload with handwritten candidates measured 1.54× against the original, below the required 1.67× after noise. The allocation candidate has no demonstrated wall-clock improvement. Use the [verification guide](Evolve-Performance.md#replay-the-profiler-guided-allocation-result) to reproduce the allocation result.

**Repository skill.** Three earlier, file-disjoint training examples informed a proposed revision. Independent agents received the buggy source and summary for `6365ec985837` and `0ff492f9f768` without the tests or solutions. The same verifier checked all 12 proposed edits. The date and file split held, but the summaries gave limited context. One group returned a score delta where the hidden tests required the absolute score. The other missed rootless versus rootful execution or an additional gate requirement. Controlled responses separately tested the full reflection loop, the four toy smoke tasks, cost regression, paired confirmation, resource creation and pinning. Those controls provide no estimate of model quality.

**Memory.** The local history had no memory-enabled runs suitable for this replay. The six-case synthetic example tests a distractor-heavy ranking problem. A disposable PostgreSQL database with pgvector verified scope and time filtering, frozen retrieval and live use of a scoped policy. A separate controlled-response test exercised paired repairs in eight isolated processes. Real adoption still requires a private time split and matched tasks with measured model usage.

**Review.** A blind reviewer on three training mutations and one clean diff informed the revised rubric. Separate reviewers evaluated the same shuffled confirmation diffs with one rubric each. The confirmation set contained three new mutations, the historical lesson-path issue introduced in `662e29ce`, and one clean control. Both reviewers left the clean example untouched. Correct file and changed-line locations determine matches. The tiny set cannot establish a general false-positive rate.

## Reproduce the checks

The [workflow guide](Evolve-Workflows.md) covers the CLI, worker, budgets, resource hand-off and integration tests. For the legacy Docker world test on a Mac where the VM shares only the home directory, set `TMPDIR` to a fresh folder under that directory. The five new workflow modes stream pinned files into guest storage and do not rely on that host bind mount.

### Validation record

The offline evolution suite discovered 162 tests. It passed 157 and skipped five environment-dependent tests. All five passed with the corresponding Docker or pgvector setup across separate runs. One combined run had a macOS bind-mount error in the legacy world test. That test passed after moving its temporary directory under the shared home folder. The combined retry stopped when the VM stopped. The isolated integration logs are the evidence for those five tests.

Another 96 tests passed across the CLI, intake and review workflows, lesson handling, code context and memory metrics. The Rust workspace passed 27 tests, formatting and Clippy with warnings treated as errors. The local hub exercised a rejected retrieval experiment and a controlled successful rubric experiment through reviewer approval.
