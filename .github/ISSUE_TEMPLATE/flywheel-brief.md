---
name: Flywheel brief
about: One brief is one patch under 24 KB, with a test that can fail.
---

## Why

Explain the problem and why this change is needed.

## What to change

Describe the smallest change that solves the problem in one patch.

## Acceptance criteria

List the observable outcomes and the test command. Say what should make the test fail.
Before finishing, measure the final patch with `git diff --cached | wc -c` and trim until it is under 24,000 bytes.

## Out of scope

List related changes that should not be made.

## Files in scope

List the repository paths this patch may add or change.
