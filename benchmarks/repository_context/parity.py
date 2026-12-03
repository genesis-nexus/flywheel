"""Portable lexical candidates for the SQLite/HelixDB parity experiment."""
from collections import Counter
import heapq
import re
import unicodedata


RANKING = "term-coverage-v1"
LEGACY = "fts5-bm25-v1"


def tokens(text):
    """Match distinct identifier components, with the same Unicode rules on both engines."""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return list(dict.fromkeys(re.findall(r"[^\W_]+", folded)))


def query_tokens(query):
    return tokens(query[:512])[:12]


def fts_token(term):
    # Keep engine tokenization out of the parity ranking, including for non-ASCII terms.
    return "t" + term.encode("utf-8").hex()


def ranked_hits(postings):
    counts = Counter()
    for locations in postings:
        counts.update(locations)
    ordered = heapq.nsmallest(32, counts, key=lambda loc: (-counts[loc], *loc))
    return [(path, line, "text") for path, line in ordered]
