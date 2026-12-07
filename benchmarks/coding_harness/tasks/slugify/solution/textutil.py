"""Text helpers."""
import re
import unicodedata


def slugify(text, max_length=None):
    # Fold accents by dropping combining marks only. Other non-ASCII characters stay, so they act as separators.
    folded = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    if max_length is not None:
        slug = slug[:max_length].rstrip("-")
    return slug
