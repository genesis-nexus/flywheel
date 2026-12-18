# Code context: 25-case token comparison

Budget unit: `o200k_base_tokens`. Budget per case: 600, 1200 for the two multi-repository cases, 2000 bytes for the absent-tokenizer case. Four arms, identical inputs and budget. Each cell is `tokens / found÷labelled`.

| Case | Tier | Tags | Labels | literal | map+sqlite | CGR | combined |
|---|---|---|---|---|---|---|---|
| c01 | 1 | symbol, cross-language | 2 | 515 / 1÷2 | 308 / 2÷2 | 399 / 2÷2 | 479 / 2÷2 |
| c02 | 1 | path | 1 | 564 / 0÷1 | 597 / 0÷1 | 58 / 1÷1 | 593 / 1÷1 |
| c03 | 1 | phrase, test | 2 | 600 / 2÷2 | 591 / 2÷2 | 30 / 0÷2 | 594 / 2÷2 |
| c04 | 5 | natural-language, multi-hop, acceptance | 4 | 600 / 1÷4 | 597 / 0÷4 | 157 / 0÷4 | 589 / 1÷4 |
| c05 | 5 | multi-hop, python-wiring | 4 | 595 / 0÷4 | 588 / 0÷4 | 250 / 1÷4 | 599 / 4÷4 |
| c06 | 2 | natural-language, multi-hop | 3 | 590 / 2÷3 | 600 / 1÷3 | 157 / 0÷3 | 591 / 2÷3 |
| c07 | 2 | natural-language | 2 | 587 / 0÷2 | 596 / 1÷2 | 95 / 0÷2 | 586 / 2÷2 |
| c08 | 2 | natural-language | 2 | 595 / 2÷2 | 587 / 2÷2 | 139 / 1÷2 | 592 / 1÷2 |
| c09 | 2 | path | 2 | 310 / 0÷2 | 574 / 1÷2 | 30 / 0÷2 | 558 / 2÷2 |
| c10 | 2 | natural-language, config | 2 | 585 / 2÷2 | 596 / 0÷2 | 121 / 1÷2 | 587 / 2÷2 |
| c11 | 2 | natural-language, test | 1 | 588 / 1÷1 | 599 / 0÷1 | 157 / 0÷1 | 592 / 1÷1 |
| c12 | 4 | cross-language, route | 2 | 595 / 2÷2 | 600 / 2÷2 | 30 / 0÷2 | 598 / 2÷2 |
| c13 | 4 | cross-language, symbol | 2 | 340 / 1÷2 | 542 / 1÷2 | 221 / 1÷2 | 597 / 2÷2 |
| c14 | 4 | natural-language, cross-language | 2 | 588 / 0÷2 | 600 / 0÷2 | 30 / 0÷2 | 596 / 1÷2 |
| c15 | 5 | multi-repo, ambiguity | 2 | 1200 / 2÷2 | 1062 / 2÷2 | 181 / 0÷2 | 1065 / 2÷2 |
| c16 | 3 | alias, ambiguity | 2 | 595 / 1÷2 | 584 / 1÷2 | 30 / 0÷2 | 566 / 2÷2 |
| c17 | 3 | re-export, ambiguity | 2 | 582 / 2÷2 | 600 / 1÷2 | 333 / 1÷2 | 596 / 2÷2 |
| c18 | 3 | negative | 0 | 30 / empty | 585 / noise | 30 / empty | 0 / empty |
| c19 | 3 | negative, symbol | 0 | 30 / empty | 138 / empty | 30 / empty | 0 / empty |
| c20 | 4 | permission | 1 | 216 / 1÷1 | 596 / 1÷1 | 121 / 1÷1 | 326 / 1÷1 |
| c21 | 4 | permission, revocation | 0 | 521 / noise | 570 / noise | 157 / noise | 589 / noise |
| c22 | 4 | stale | 1 | 506 / 1÷1 | 599 / 0÷1 | not run | 236 / 0÷1 |
| c23 | 3 | disabled | 2 | 591 / 1÷2 | 600 / 1÷2 | not run | 600 / 1÷2 |
| c24 | 3 | budget, bytes | 2 | 1255 / 1÷2 | 1438 / 1÷2 | 157 / 0÷2 | 676 / 1÷2 |
| c25 | 5 | multi-repo, multi-hop, acceptance | 5 | 1194 / 2÷5 | 763 / 1÷5 | 281 / 0÷5 | 1076 / 1÷5 |

