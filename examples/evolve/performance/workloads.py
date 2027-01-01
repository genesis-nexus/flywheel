"""Generate long source lines, repeated search terms and Unicode edge cases."""
import argparse
import json
import random

parser = argparse.ArgumentParser()
parser.add_argument("--seed", type=int, required=True)
parser.add_argument("--size", type=int, required=True)
options = parser.parse_args()
rng = random.Random(options.seed)
calls = []
for i in range(24):
    vocabulary = ["".join(rng.choices("abcdefghijklmno", k=8)) for _ in range(64)]
    tokens = rng.choices(vocabulary, k=options.size // 9 + 1)
    line = " ".join(tokens)[:options.size]
    terms = rng.sample(vocabulary, 36)
    if i % 6 == 0:
        terms += [terms[0].upper(), "missing", "ß"]
        line = "ß… " + line
    if i % 7 == 0:
        terms = ["never-present", "not-present"]
    if i % 11 == 0:
        terms = []
    calls.append({"args": [line, terms], "kwargs": {"span": rng.choice([30, 100, 180, 250])}})
print(json.dumps(calls, ensure_ascii=False))
