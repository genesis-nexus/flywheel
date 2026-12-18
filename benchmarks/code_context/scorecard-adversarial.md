# Adversarial suite: 16 cases on a synthetic monorepo

Budget unit `utf8_bytes`, 600 tokens per case except a14 (1200) and a16 (300). Each cell is `tokens / found÷labelled`.

| Case | Tier | Tags | Labels | literal | codecontext | verdict |
|---|---|---|---|---|---|---|
| a01 | 4 | generated, adversarial | 1 | 595 / 0÷1 | 579 / 1÷1 | codecontext |
| a02 | 4 | vendored, adversarial | 1 | 561 / 1÷1 | 600 / 1÷1 | neither |
| a03 | 4 | monorepo, alias, adversarial | 2 | 600 / 1÷2 | 598 / 1÷2 | neither |
| a04 | 4 | oversized, adversarial | 1 | 571 / 1÷1 | 562 / 1÷1 | neither |
| a05 | 4 | minified, adversarial | 1 | 568 / 0÷1 | 550 / 0÷1 | neither |
| a06 | 5 | nesting, adversarial | 1 | 256 / 0÷1 | 470 / 0÷1 | neither |
| a07 | 4 | test-answer, adversarial | 1 | 575 / 1÷1 | 556 / 1÷1 | neither |
| a08 | 5 | common-phrase, adversarial | 1 | 551 / 0÷1 | 596 / 1÷1 | codecontext |
| a09 | 5 | collision, generated, adversarial | 1 | 393 / 0÷1 | 571 / 1÷1 | codecontext |
| a10 | 5 | wrong-file, adversarial | 1 | 592 / 0÷1 | 600 / 1÷1 | codecontext |
| a11 | 3 | negative, adversarial | 0 | 134 / noise | 0 / empty | neither |
| a12 | 3 | negative, adversarial | 0 | 53 / empty | 0 / empty | neither |
| a13 | 4 | permission, adversarial | 1 | 551 / 0÷1 | 596 / 1÷1 | codecontext |
| a14 | 5 | multi-repo, route, adversarial | 3 | 1182 / 3÷3 | 1167 / 3÷3 | neither |
| a15 | 5 | renamed, adversarial | 1 | 170 / 0÷1 | 403 / 1÷1 | codecontext |
| a16 | 5 | oversized, budget, adversarial | 1 | 278 / 0÷1 | 281 / 1÷1 | codecontext |
