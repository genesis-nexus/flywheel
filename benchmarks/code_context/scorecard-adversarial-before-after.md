# Adversarial suite: before and after, same cases, same environment

Token budgets (`o200k_base`), 600 per case except a14 (1200) and a16 (300).

| Case | Trap | before | after |
|---|---|---|---|
| a01 | generated, adversarial | 1÷1 +leak | 1÷1 |
| a02 | vendored, adversarial | 1÷1 +leak | 1÷1 |
| a03 | monorepo, alias, adversarial | 2÷2 | 2÷2 |
| a04 | oversized, adversarial | 1÷1 | 1÷1 |
| a05 | minified, adversarial | 0÷1 | 1÷1 |
| a06 | nesting, adversarial | 0÷1 | 0÷1 |
| a07 | test-answer, adversarial | 1÷1 | 1÷1 |
| a08 | common-phrase, adversarial | 1÷1 | 1÷1 |
| a09 | collision, generated, adversarial | 1÷1 +leak | 1÷1 |
| a10 | wrong-file, adversarial | 1÷1 | 1÷1 |
| a11 | negative, adversarial | 0÷0 | 0÷0 |
| a12 | negative, adversarial | 0÷0 | 0÷0 |
| a13 | permission, adversarial | 1÷1 | 1÷1 |
| a14 | multi-repo, route, adversarial | 3÷3 | 3÷3 |
| a15 | renamed, adversarial | 0÷1 | 1÷1 |
| a16 | oversized, budget, adversarial | 1÷1 | 1÷1 |

Totals: before 14 of 17 with 3 leaks at 394 tokens per location; after 16 of 17 with no leaks at 372 tokens per location. Plain search: 14 of 17 with 3 leaks, unchanged, because the fixes are in the package and not in the baseline.
