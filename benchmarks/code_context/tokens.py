"""Offline token counting for delivered context packets.

The packet budget is counted in model tokens when the pinned offline vocabulary is
available, and in UTF-8 bytes otherwise. Both counters are deterministic; the unit
used is recorded on every measurement so a byte run is never read as a token run.
"""
from hashlib import sha1, sha256
import os
from pathlib import Path

VOCAB_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
VOCAB_SHA = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
TIKTOKEN_VERSION = "0.12.0"


def cached_vocabulary(cache):
    """Return the pinned vocabulary path, or None when the cache does not hold it."""
    if cache is None:
        return None
    candidate = Path(cache) / sha1(VOCAB_URL.encode()).hexdigest()
    if candidate.is_file() and sha256(candidate.read_bytes()).hexdigest() == VOCAB_SHA:
        return candidate
    return None


def counter(cache=None):
    """Return (count, unit). Never downloads: an absent vocabulary yields byte units."""
    vocabulary = cached_vocabulary(cache)
    if vocabulary is not None:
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
