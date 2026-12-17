"""Count a delivered packet the way the receiving model will.

o200k_base when the pinned vocabulary is cached, UTF-8 bytes otherwise. Both are
deterministic, and the unit is recorded so a byte run is never read as a token run.
"""
from hashlib import sha1, sha256
import os
from pathlib import Path

VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
VOCAB_SHA = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
TIKTOKEN_VERSION = "0.12.0"


def cached_vocabulary(cache):
    if cache is None:
        return None
    candidate = Path(cache) / sha1(VOCAB_URL.encode()).hexdigest()
    if candidate.is_file() and sha256(candidate.read_bytes()).hexdigest() == VOCAB_SHA:
        return candidate
    return None


def counter(cache=None):
    """Return (count, unit). Never downloads; an absent vocabulary yields byte units."""
    if cached_vocabulary(cache) is not None:
        try:
            from importlib import metadata
            import tiktoken
        except ImportError:
            tiktoken = None
        else:
            if metadata.version("tiktoken") == TIKTOKEN_VERSION:
                os.environ["TIKTOKEN_CACHE_DIR"] = str(Path(cache).resolve())
                encoding = tiktoken.get_encoding("o200k_base")
                return (lambda text: len(encoding.encode_ordinary(text))), "o200k_base_tokens"
    return (lambda text: len(text.encode("utf-8"))), "utf8_bytes"


def download_vocabulary(cache):
    """One-time setup: fetch the pinned vocabulary and verify its digest."""
    from urllib.request import urlopen
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / sha1(VOCAB_URL.encode()).hexdigest()
    if target.is_file() and sha256(target.read_bytes()).hexdigest() == VOCAB_SHA:
        return target
    with urlopen(VOCAB_URL, timeout=60) as response:
        vocabulary = response.read()
    if sha256(vocabulary).hexdigest() != VOCAB_SHA:
        raise ValueError("Downloaded vocabulary digest mismatch")
    target.write_bytes(vocabulary)
    return target
