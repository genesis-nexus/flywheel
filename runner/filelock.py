"""One advisory exclusive lock per file, on POSIX and on Windows.

Three writers in this tree take an exclusive lock on a small lock file so two runs
finishing together cannot interleave: the account pool, the lesson library and the
memory log. `fcntl.flock` only exists on POSIX, so importing those modules failed
outright on Windows and the whole workspace suite could not even load there. This
module keeps one behaviour and picks the platform primitive behind it.
"""
from contextlib import contextmanager
import os
import sys

if sys.platform == "win32":  # pragma: no cover - exercised on the Windows runner
    import msvcrt

    def _lock(handle):
        # msvcrt locks a byte range, so the lock file always holds one byte.
        handle.seek(0)
        if handle.read(1) == b"":
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)

    def _unlock(handle):
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)

    def lock_path(path):
        """Open one lock file, ready for `exclusive`."""
        descriptor = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
        return os.fdopen(descriptor, "r+b")
else:
    import fcntl

    def _lock(handle):
        fcntl.flock(handle, fcntl.LOCK_EX)

    def _unlock(handle):
        fcntl.flock(handle, fcntl.LOCK_UN)

    def lock_path(path):
        return open(str(path), "a+")


class exclusive:
    """`with exclusive(path):` holds the lock until the block ends."""

    def __init__(self, path):
        self.path = path
        self.handle = None

    def __enter__(self):
        self.handle = lock_path(self.path)
        _lock(self.handle)
        return self.handle

    def __exit__(self, *exc):
        try:
            _unlock(self.handle)
        finally:
            self.handle.close()
        return False


@contextmanager
def exclusive_handle(handle):
    """Lock an already-open binary handle. Used where the caller owns the descriptor."""
    _lock(handle)
    try:
        yield handle
    finally:
        _unlock(handle)
