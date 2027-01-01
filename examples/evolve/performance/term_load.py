"""Allocation stress test. Each query term occurs in a generated source line."""
import argparse
import json
import random

parser = argparse.ArgumentParser()
parser.add_argument("--seed", type=int, required=True)
parser.add_argument("--size", type=int, required=True)
options = parser.parse_args()
rng = random.Random(options.seed)
calls = []
for _ in range(6):
    terms = [f"item_{value:05d}" for value in rng.sample(range(100_000), options.size)]
    line = "const inventory = [" + ", ".join(terms) + "];"
    rng.shuffle(terms)
    calls.append({"args": [line, terms]})
print(json.dumps(calls))
