# Code context: 25-case token comparison

Budget unit: `o200k_base_tokens`. Budget per case: 600, 1200 for the two multi-repository cases, 2000 bytes for the absent-tokenizer case. Four arms, identical inputs and budget. Each cell is `tokens / found÷labelled`.

| Case | Tier | Tags | Labels | literal | map+sqlite | CGR | combined |
|---|---|---|---|---|---|---|---|
| c01 | 1 | symbol, cross-language | 2 | 515 / 1÷2 | 308 / 2÷2 | 399 / 2÷2 | 596 / 2÷2 |
| c02 | 1 | path | 1 | 564 / 0÷1 | 597 / 0÷1 | 58 / 1÷1 | 593 / 1÷1 |
| c03 | 1 | phrase, test | 2 | 588 / 2÷2 | 594 / 2÷2 | 33 / 0÷2 | 591 / 2÷2 |
| c04 | 5 | natural-language, multi-hop, acceptance | 4 | 599 / 1÷4 | 600 / 0÷4 | 160 / 0÷4 | 592 / 1÷4 |
| c05 | 5 | multi-hop, python-wiring | 4 | 595 / 0÷4 | 588 / 0÷4 | 250 / 1÷4 | 595 / 4÷4 |
| c06 | 2 | natural-language, multi-hop | 3 | 593 / 2÷3 | 593 / 1÷3 | 160 / 0÷3 | 584 / 2÷3 |
| c07 | 2 | natural-language | 2 | 590 / 0÷2 | 599 / 1÷2 | 98 / 0÷2 | 588 / 2÷2 |
| c08 | 2 | natural-language | 2 | 598 / 2÷2 | 590 / 2÷2 | 142 / 1÷2 | 591 / 1÷2 |
| c09 | 2 | path | 2 | 313 / 0÷2 | 577 / 1÷2 | 33 / 0÷2 | 561 / 2÷2 |
| c10 | 2 | natural-language, config | 2 | 588 / 2÷2 | 599 / 0÷2 | 124 / 1÷2 | 588 / 2÷2 |
| c11 | 2 | natural-language, test | 1 | 591 / 1÷1 | 599 / 0÷1 | 160 / 0÷1 | 595 / 1÷1 |
| c12 | 4 | cross-language, route | 2 | 598 / 2÷2 | 599 / 2÷2 | 33 / 0÷2 | 597 / 2÷2 |
| c13 | 4 | cross-language, symbol | 2 | 343 / 1÷2 | 545 / 1÷2 | 224 / 1÷2 | 600 / 2÷2 |
| c14 | 4 | natural-language, cross-language | 2 | 591 / 0÷2 | 576 / 0÷2 | 33 / 0÷2 | 596 / 2÷2 |
| c15 | 5 | multi-repo, ambiguity | 2 | 1200 / 2÷2 | 1062 / 2÷2 | 181 / 0÷2 | 1077 / 2÷2 |
| c16 | 3 | alias, ambiguity | 2 | 598 / 1÷2 | 587 / 1÷2 | 33 / 0÷2 | 594 / 2÷2 |
| c17 | 3 | re-export, ambiguity | 2 | 585 / 2÷2 | 600 / 1÷2 | 336 / 1÷2 | 590 / 2÷2 |
| c18 | 3 | negative | 0 | 33 / empty | 588 / noise | 33 / empty | 0 / empty |
| c19 | 3 | negative, symbol | 0 | 33 / empty | 141 / empty | 33 / empty | 0 / empty |
| c20 | 4 | permission | 1 | 219 / 1÷1 | 599 / 1÷1 | 124 / 1÷1 | 329 / 1÷1 |
| c21 | 4 | permission, revocation | 0 | 524 / noise | 573 / noise | 160 / noise | 595 / noise |
| c22 | 4 | stale | 1 | 509 / 1÷1 | 585 / 0÷1 | not run | 573 / 1÷1 |
| c23 | 3 | disabled | 2 | 594 / 1÷2 | 573 / 1÷2 | not run | 573 / 1÷2 |
| c24 | 3 | budget, bytes | 2 | 1258 / 1÷2 | 1441 / 1÷2 | 160 / 0÷2 | 980 / 1÷2 |
| c25 | 5 | multi-repo, multi-hop, acceptance | 5 | 1194 / 2÷5 | 763 / 1÷5 | 281 / 0÷5 | 1195 / 2÷5 |

