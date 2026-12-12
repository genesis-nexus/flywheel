---
name: Flywheel brief
about: One brief is one patch under 24 KB, with a test that can fail.
---

## Why

Read `docs/Self-Build-Lessons.md` first and follow it.
Explain the problem and why this change is needed.

## What to change

Describe the smallest change that solves the problem in one patch.
Change only what this section names. Leave nearby text, commands and wording as they are.

## Acceptance criteria

List the observable outcomes and the test command. Say what should make the test fail.
Before finishing, measure the final patch with `git diff --cached | wc -c` and trim until it is under 24,000 bytes.
Each criterion must be checkable by a command or by reading the diff. Cite an issue or PR number only after confirming its title.

## Out of scope

List related changes that should not be made.
Anything not named under What to change, including rewording of existing text.

## Files in scope

List the repository paths this patch may add or change.
