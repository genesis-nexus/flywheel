"""A bounded OpenAI-compatible embedding client. Its credentials stay in this service."""
import hashlib
import json
import math
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Embeddings:
    def __init__(self, url, model, dimensions, key=None):
        u = urlsplit(url)
        if not (u.hostname and (u.scheme == "https" or
                (u.scheme == "http" and u.hostname in ("127.0.0.1", "localhost", "::1")))):
            raise ValueError("Use an HTTPS embedding endpoint or loopback HTTP")
        if u.username or u.password or u.query or u.fragment or not model or not 1 <= dimensions <= 16000:
            raise ValueError("Invalid embedding configuration")
        self.url, self.model, self.dimensions, self.key = url, model, dimensions, key
        self.space = hashlib.sha256(json.dumps([url, model, dimensions]).encode()).hexdigest()

    def vector(self, text):
        payload = {"model": self.model, "input": text}
        headers = {"Content-Type": "application/json"}
        if self.key:
            headers["Authorization"] = "Bearer " + self.key
        request = Request(self.url, json.dumps(payload).encode(), headers)
        with build_opener(NoRedirect).open(request, timeout=1.5) as response:
            data = response.read(1_000_001)
        if len(data) > 1_000_000:
            raise ValueError("Embedding response exceeded limit")
        vector = json.loads(data)["data"][0]["embedding"]
        if (not isinstance(vector, list) or len(vector) != self.dimensions or
                not all(type(n) in (int, float) and math.isfinite(n) and abs(n) <= 1e15 for n in vector)
                or not any(vector)):
            raise ValueError("Invalid embedding vector")
        return json.dumps(vector, allow_nan=False)
