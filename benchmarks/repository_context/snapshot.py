"""Read-only benchmark source capability. The broker supplies the mirror and grant."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


FORMAT = "flywheel.context.v1"
EXTRACTOR = "python-ast-v1"
MAX_FILE = 256 * 1024
MAX_TOTAL = 8 * 1024 * 1024


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class Grant:
    owner: str
    repository: str
    sha: str
    paths: tuple


class Snapshot:
    def __init__(self, mirror, grant, *, owner, repository, sha):
        if (owner, repository, sha) != (grant.owner, grant.repository, grant.sha):
            raise PermissionError("Snapshot is outside the admitted grant")
        if not owner or not repository or not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError("Expected a scoped repository and full commit SHA")
        self.mirror = Path(mirror)
        self.repository, self.sha = repository, sha
        if not isinstance(grant.paths, (list, tuple)) or not all(isinstance(p, str) for p in grant.paths):
            raise ValueError("Grant paths must be a list of files")
        paths = sorted(set(grant.paths))
        for name in paths:
            path = PurePosixPath(name)
            if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name:
                raise ValueError("Grant paths must be canonical relative files")
        self.identity = dict(format=FORMAT, extractor=EXTRACTOR, parser=sys.implementation.cache_tag, owner=owner,
                             repository=repository, sha=sha,
                             policy=digest([paths, MAX_FILE, MAX_TOTAL, "regular-utf8-v1"]))
        self.key = digest(self.identity)
        self.files = {}
        self._lines = {}
        if self.git("cat-file", "-t", sha).strip() != b"commit":
            raise ValueError("Pinned object must be a commit")
        allowed = set(paths)
        for offset in range(0, len(paths), 128):
            listing = self.git("ls-tree", "-lz", "--full-tree", sha, "--", *paths[offset:offset + 128])
            for row in listing.split(b"\0"):
                if not row:
                    continue
                meta, raw_path = row.split(b"\t", 1)
                mode, kind, blob, size = meta.decode("ascii").split()
                name = raw_path.decode()
                if name in allowed and mode in ("100644", "100755") and kind == "blob" and int(size) <= MAX_FILE:
                    self.files[name] = (blob, int(size))
        if sum(size for _, size in self.files.values()) > MAX_TOTAL:
            raise ValueError("Admitted context exceeds snapshot limit")

    def git(self, *args):
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="",
                   GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")
        return subprocess.check_output(["git", "--no-replace-objects", "--literal-pathspecs",
                                        "-C", str(self.mirror), *args], timeout=15, env=env)

    def lines(self, path):
        if path not in self.files:
            raise PermissionError("Source path is outside this snapshot")
        if path not in self._lines:
            blob, _ = self.files[path]
            data = self.git("cat-file", "blob", blob)
            try:
                lines = [] if b"\0" in data else data.decode("utf-8").split("\n")
            except UnicodeDecodeError:
                lines = []
            if lines and lines[-1] == "":
                lines.pop()
            self._lines[path] = [line.removesuffix("\r") for line in lines]
        return self._lines[path]
