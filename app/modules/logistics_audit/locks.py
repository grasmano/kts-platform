"""Module-wide locks on PostgreSQL advisory locks (replaces ``process_lock`` and the in-process
analysis lock of kts-logistics-auditor, audit R3).

The old application ran one process on one machine: a file lock and a ``threading.Lock`` were
enough. On the server several web processes and the worker share one database, so the lock is
the database's: a session-level advisory lock held on its own connection for the duration of
the block, released when the block ends or the connection dies.

``exclusive`` waits without a time limit, as the file lock did: giving up would turn a slow
import into a refusal of a file that has nothing wrong with it. ``attempt`` does not wait: an
analysis already running is reported as busy (``ANALYSIS_BUSY``), as before.
"""

import hashlib
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

from sqlalchemy import Connection, Engine, func, select
from sqlalchemy.orm import Session, sessionmaker

NAMESPACE: Final = "logistics_audit"
IMPORT: Final = "import"
ANALYSIS: Final = "analysis"
# Between two tries of a lock taken elsewhere: short at first, never longer than a second.
FIRST_PAUSE_SECONDS: Final = 0.05
LONGEST_PAUSE_SECONDS: Final = 1.0

logger = logging.getLogger(__name__)


def lock_key(name: str) -> int:
    """A stable signed 64-bit key for a lock of this module."""
    digest = hashlib.sha256(f"{NAMESPACE}:{name}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def _engine(factory: sessionmaker[Session]) -> Engine:
    bind = factory.kw.get("bind")
    if not isinstance(bind, Engine):
        raise TypeError("the session factory is not bound to an engine")
    return bind


@contextmanager
def exclusive(factory: sessionmaker[Session], name: str) -> Iterator[None]:
    """Hold the lock for the block; wait for it without a limit.

    The wait holds no connection: each try takes a pooled connection for one short
    ``pg_try_advisory_lock`` and gives it back when the lock is taken elsewhere. A queue of
    imports waiting on held connections could otherwise empty the pool, and the import holding
    the lock could not get the connection it needs to finish (review WP3). No statement waits
    either, so the role's statement timeout never cuts a wait short.
    """
    key = lock_key(name)
    engine = _engine(factory)
    pause = FIRST_PAUSE_SECONDS
    while True:
        connection = engine.connect()
        taken = _try(connection, key)
        if taken:
            break
        connection.close()
        time.sleep(pause)
        pause = min(pause * 2, LONGEST_PAUSE_SECONDS)
    try:
        yield
    finally:
        _release(connection, key)
        connection.close()


@contextmanager
def attempt(factory: sessionmaker[Session], name: str) -> Iterator[bool]:
    """Yields whether the lock was taken; when it was, it is held until the block ends."""
    key = lock_key(name)
    with _engine(factory).connect() as connection:
        taken = _try(connection, key)
        try:
            yield taken
        finally:
            if taken:
                _release(connection, key)


def _try(connection: Connection, key: int) -> bool:
    """One try of the lock. When it fails half way (the lock may be held, the commit not done),
    the connection is closed for good rather than pooled: a pooled connection still holding the
    lock would keep the module busy for everyone (review WP3, cycle 2)."""
    try:
        taken = bool(connection.execute(select(func.pg_try_advisory_lock(key))).scalar())
        connection.commit()
    except BaseException:
        connection.invalidate()
        connection.close()
        raise
    return taken


def _release(connection: Connection, key: int) -> None:
    """Release the lock; when that is not confirmed, the connection is closed instead of going
    back to the pool. A rollback does not release a session-level lock, so a pooled connection
    that still held it would keep the import or the analysis busy for everyone (review WP3);
    closing the database session releases it."""
    try:
        released = bool(connection.execute(select(func.pg_advisory_unlock(key))).scalar())
        connection.commit()
    except Exception:
        logger.warning("locks.release_failed")
        released = False
    if not released:
        connection.invalidate()
