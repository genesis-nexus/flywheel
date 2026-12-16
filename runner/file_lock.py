"""One exclusive lock on an open lock file, on POSIX and on Windows.

POSIX takes ``fcntl.flock``, exactly as the callers did before. Windows has no ``fcntl``, so it locks the first byte
of the file with ``msvcrt.locking``, polling while another process holds it (``LK_LOCK`` gives up after ten
seconds; ``flock`` waits). Both are released when the handle is closed. Neither module is imported until a lock is
taken, so importing a caller never fails on the other platform. ``POSIX`` picks the branch and tests may patch it.
"""
import os
import time

POSIX = os.name != "nt"
POLL_SECONDS = 0.05


def _fd(handle):
    return handle if isinstance(handle, int) else handle.fileno()


def lock(handle, blocking=True):
    """Hold an exclusive lock on ``handle`` (a file object or descriptor).

    With ``blocking=False`` a lock held elsewhere raises ``BlockingIOError`` instead of waiting."""
    fd = _fd(handle)
    if POSIX:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    import msvcrt
    while True:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            if not blocking:
                raise BlockingIOError("the lock is held by another process") from None
        time.sleep(POLL_SECONDS)


def unlock(handle):
    """Release a lock taken with ``lock`` before the handle is closed."""
    fd = _fd(handle)
    if POSIX:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
        return
    import msvcrt
    os.lseek(fd, 0, os.SEEK_SET)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
