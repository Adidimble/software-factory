"""Locks the operating system releases for us when a process dies.

A pid file lies after a crash, and a reused pid lies worse. A lock on an open
file cannot: if nobody holds it, nobody is running. That is how the UI knows
whether a run is alive, and how two runs are kept off the same clone.
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager
from pathlib import Path


class Busy(RuntimeError):
    pass


def _try(fh) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _release(fh) -> None:
    if os.name == "nt":
        import msvcrt
        fh.seek(0)
        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(fh, fcntl.LOCK_UN)


@contextmanager
def hold(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as fh:
        # is_held() takes the lock for an instant to test it; do not mistake a
        # glance from the UI for another run.
        for attempt in range(10):
            if _try(fh):
                break
            time.sleep(0.05)
        else:
            raise Busy(str(path))
        try:
            yield
        finally:
            _release(fh)


def is_held(path: Path) -> bool:
    if not path.exists():
        return False
    with open(path, "a+b") as fh:
        if _try(fh):
            _release(fh)
            return False
        return True
