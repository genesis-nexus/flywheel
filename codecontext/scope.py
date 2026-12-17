"""What the tool may read: one repository, one revision, an explicit path list.

The scope is supplied from outside. Nothing here guesses a repository root, reads
outside the allowlist, or follows a repository's own settings. A path outside the
scope raises PermissionError, so a caller cannot leak it by asking for it.
"""
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys

FORMAT = "codecontext.scope.v1"
MAX_FILE = 256 * 1024
MAX_TOTAL = 8 * 1024 * 1024


def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class Scope:
    """A repository, a full commit SHA and the files the caller may read."""
    repository: str
    revision: str
    paths: tuple = ()
    root: str = ""
    max_file: int = MAX_FILE
    max_total: int = MAX_TOTAL

    def __post_init__(self):
        if not re.fullmatch("[0-9a-f]{40}", self.revision or ""):
            raise ValueError("Scope needs a full 40-character commit SHA")
        names = tuple(sorted(set(self.paths)))
        for name in names:
            path = PurePosixPath(name)
            if not path.parts or path.is_absolute() or ".." in path.parts or str(path) != name:
                raise ValueError("Scope paths must be canonical relative files")
        object.__setattr__(self, "paths", names)

    @property
    def identity(self):
        return {"format": FORMAT, "repository": self.repository, "revision": self.revision,
                "paths": list(self.paths), "max_file": self.max_file, "max_total": self.max_total,
                "parser": sys.implementation.cache_tag}

    @property
    def key(self):
        return digest(self.identity)


class Source:
    """Read the scoped files at exactly that revision, through git, with no ambient config."""

    def __init__(self, scope, root=None):
        self.scope = scope
        self.root = Path(root or scope.root or ".").resolve()
        self.files, self._lines = {}, {}
        if not (self.root / ".git").exists():
            raise ValueError(f"{self.root} is not a git checkout")
        if self.git("cat-file", "-t", scope.revision).strip() != b"commit":
            raise ValueError("Pinned object must be a commit")
        allowed = set(scope.paths)
        for offset in range(0, len(scope.paths), 128):
            listing = self.git("ls-tree", "-lz", "--full-tree", scope.revision,
                               "--", *scope.paths[offset:offset + 128])
            for row in listing.split(b"\0"):
                if not row:
                    continue
                meta, raw = row.split(b"\t", 1)
                mode, kind, blob, size = meta.decode("ascii").split()
                name = raw.decode()
                if name in allowed and mode in ("100644", "100755") and kind == "blob" \
                        and int(size) <= scope.max_file:
                    self.files[name] = (blob, int(size))
        if sum(size for _, size in self.files.values()) > scope.max_total:
            raise ValueError("Scoped source exceeds the size limit")

    def git(self, *args):
        environment = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
        environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                           GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")
        return subprocess.check_output(
            ["git", "--no-replace-objects", "--literal-pathspecs", "-C", str(self.root), *args],
            timeout=20, env=environment)

    def lines(self, path):
        if path not in self.files:
            raise PermissionError(f"{path} is outside this scope")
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

    def read(self, path):
        return "\n".join(self.lines(path))

    @property
    def identity(self):
        return self.scope.identity

    @property
    def key(self):
        return self.scope.key

    @property
    def repository(self):
        return self.scope.repository

    @property
    def sha(self):
        return self.scope.revision


def discover_paths(root, revision, *, max_files=4000):
    """Offer a caller a starting scope: every regular text file at that revision."""
    def git(*args):
        return subprocess.check_output(["git", "-C", str(root), *args], text=True, timeout=60)

    listing = git("ls-tree", "-r", "-l", "--full-tree", revision)
    paths = []
    for row in listing.splitlines():
        meta, _, name = row.partition("\t")
        mode, kind, blob, size = meta.split()
        if kind != "blob" or mode not in ("100644", "100755"):
            continue
        if int(size) > MAX_FILE:
            continue
        paths.append(name)
        if len(paths) == max_files:
            break
    return tuple(paths)
