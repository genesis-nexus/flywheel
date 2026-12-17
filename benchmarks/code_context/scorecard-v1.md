# Code context: 25-case token comparison (v1)

Measured 17 December 2026 with `o200k_base` (tiktoken 0.12.0, pinned vocabulary). Two fixture
repositories plus this repository at `a37a127`; four arms on identical inputs and budget.
Each cell is `tokens delivered / hand-labelled locations found ÷ labelled`.

| Case | Tier | Tags | Labels | literal | map+sqlite | CGR | combined |
|---|---|---|---|---|---|---|---|
| c01 | 1 | symbol, cross-language | 2 | 170 / 1÷2 | 308 / 2÷2 | 399 / 2÷2 | 596 / 2÷2 |
| c02 | 1 | path | 1 | 564 / 0÷1 | 597 / 0÷1 | 58 / 1÷1 | 593 / 1÷1 |
| c03 | 1 | phrase, test | 2 | 598 / 2÷2 | 591 / 2÷2 | 30 / 0÷2 | 588 / 2÷2 |
| c04 | 5 | natural-language, multi-hop, acceptance | 4 | 600 / 1÷4 | 597 / 0÷4 | 157 / 0÷4 | 589 / 1÷4 |
| c05 | 5 | multi-hop, python-wiring | 4 | 590 / 0÷4 | 588 / 0÷4 | 250 / 1÷4 | 595 / 4÷4 |
| c06 | 2 | natural-language, multi-hop | 3 | 590 / 2÷3 | 600 / 1÷3 | 157 / 0÷3 | 600 / 2÷3 |
| c07 | 2 | natural-language | 2 | 572 / 0÷2 | 596 / 1÷2 | 95 / 0÷2 | 600 / 2÷2 |
| c08 | 2 | natural-language | 2 | 595 / 2÷2 | 587 / 2÷2 | 139 / 1÷2 | 588 / 1÷2 |
| c09 | 2 | path | 2 | 310 / 0÷2 | 574 / 1÷2 | 30 / 0÷2 | 558 / 2÷2 |
| c10 | 2 | natural-language, config | 2 | 589 / 2÷2 | 596 / 0÷2 | 121 / 1÷2 | 598 / 2÷2 |
| c11 | 2 | natural-language, test | 1 | 588 / 1÷1 | 599 / 0÷1 | 157 / 0÷1 | 592 / 1÷1 |
| c12 | 4 | cross-language, route | 2 | 600 / 2÷2 | 600 / 2÷2 | 30 / 0÷2 | 594 / 2÷2 |
| c13 | 4 | cross-language, symbol | 2 | 340 / 1÷2 | 542 / 1÷2 | 221 / 1÷2 | 597 / 2÷2 |
| c14 | 4 | natural-language, cross-language | 2 | 597 / 0÷2 | 600 / 0÷2 | 30 / 0÷2 | 593 / 2÷2 |
| c15 | 5 | multi-repo, ambiguity | 2 | 1199 / 2÷2 | 1063 / 2÷2 | 182 / 0÷2 | 1078 / 2÷2 |
| c16 | 3 | alias, ambiguity | 2 | 595 / 1÷2 | 584 / 1÷2 | 30 / 0÷2 | 600 / 2÷2 |
| c17 | 3 | re-export, ambiguity | 2 | 582 / 2÷2 | 600 / 1÷2 | 333 / 1÷2 | 598 / 2÷2 |
| c18 | 3 | negative | 0 | 30 / empty | 585 / noise | 30 / empty | 0 / empty |
| c19 | 3 | negative, symbol | 0 | 30 / empty | 138 / empty | 30 / empty | 0 / empty |
| c20 | 4 | permission | 1 | 216 / 1÷1 | 596 / 1÷1 | 121 / 1÷1 | 326 / 1÷1 |
| c21 | 4 | permission, revocation | 0 | 521 / noise | 570 / noise | 157 / noise | 592 / noise |
| c22 | 4 | stale | 1 | 506 / 1÷1 | 599 / 0÷1 | not run | 598 / 1÷1 |
| c23 | 3 | disabled | 2 | 591 / 1÷2 | 600 / 1÷2 | not run | 600 / 1÷2 |
| c24 | 3 | budget, bytes | 2 | 1255 / 1÷2 | 1438 / 1÷2 | 157 / 0÷2 | 977 / 1÷2 |
| c25 | 5 | multi-repo, multi-hop, acceptance | 5 | 1193 / 2÷5 | 764 / 1÷5 | 282 / 0÷5 | 1196 / 2÷5 |

## Budget sweep

| Budget | literal recall | literal tokens/location | map+sqlite recall | map+sqlite tokens/location | CGR recall | CGR tokens/location | combined recall | combined tokens/location |
|---|---|---|---|---|---|---|---|---|
| 300 | 0.458 | 367.7 | 0.229 | 770.0 | 0.2 | 309.6 | 0.667 | 262.2 |
| 600 | 0.521 | 560.8 | 0.417 | 775.6 | 0.2 | 355.1 | 0.792 | 390.7 |
| 1200 | 0.708 | 738.8 | 0.478 | 1124.0 | 0.2 | 343.3 | 0.812 | 517.0 |

## Cases where plain search wins

Plain literal search delivered at least as many labelled locations with no more tokens:

- 300 tokens: `c01`, `c04`, `c08`, `c11`, `c12`, `c15`, `c16`, `c20`, `c21`, `c22`, `c24`
- 600 tokens: `c06`, `c10`, `c11`, `c17`, `c20`, `c21`, `c22`, `c25`
- 1200 tokens: `c20`, `c22`

## Cases no arm solves at 600 tokens

`c04` reaches 1 of 4 labelled locations at 300, 600 and 1200 tokens (literal search: 1, 1 and 2).
`c25` reaches 2 of 5 at 1200 (literal search: 2; 3 at 2400). Four to five scattered roles across
two languages and two repositories do not fit a 600-token packet, and the ranking prefers the
wiring and route evidence over the selector and the assertion.
