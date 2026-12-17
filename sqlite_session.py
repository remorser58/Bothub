"""Thread-local SQLite connections for a Discord listener's private stores."""
from collections.abc import Iterator
from contextlib import ExitStack, closing, contextmanager
import os
from pathlib import Path
import sqlite3
import stat
import threading

_local = threading.local()


@contextmanager
def session() -> Iterator[None]:
    """Keep connections, never transactions, until this listener exits."""
    previous = getattr(_local, "scope", None)
    with ExitStack() as stack:
        _local.scope = (stack, {})
        try:
            yield
        finally:
            _local.scope = previous


def _open(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.absolute().as_uri() + "?mode=rw", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def private_file(path: Path, inode: tuple[int, int]) -> bool:
    """Check the owner's original file even when reusing a connection."""
    st = path.lstat()
    return (stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and st.st_nlink == 1
            and not st.st_mode & 0o077 and (st.st_dev, st.st_ino) == inode)


@contextmanager
def transaction(path: Path, inode: tuple[int, int]) -> Iterator[sqlite3.Connection]:
    """Reuse only a connection opened for this path and file identity."""
    scope = getattr(_local, "scope", None)
    if scope is None:
        with closing(_open(path)) as db, db:
            yield db
        return
    stack, connections = scope
    key = (path, inode)
    if key not in connections:
        db = stack.enter_context(closing(_open(path)))
        db.execute("PRAGMA cache_size=-128")  # KiB per long-lived connection
        connections[key] = db
    with connections[key] as db:
        yield db
