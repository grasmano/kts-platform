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
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

from sqlalchemy import Connection, Engine, func, select, text
from sqlalchemy.orm import Session, sessionmaker

NAMESPACE: Final = "logistics_audit"
IMPORT: Final = "import"
ANALYSIS: Final = "analysis"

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
    key = lock_key(name)
    with _engine(factory).connect() as connection:
        # The wait is not a slow statement: the web role's statement timeout (30 s) would turn a
        # queue behind a long import into an error. Only this connection waits without a limit;
        # RESET gives it back its own timeout before any other statement runs on it.
        connection.execute(text("SET statement_timeout = 0"))
        try:
            connection.execute(select(func.pg_advisory_lock(key)))
        finally:
            connection.execute(text("RESET statement_timeout"))
            connection.commit()
        try:
            yield
        finally:
            _release(connection, key)


@contextmanager
def attempt(factory: sessionmaker[Session], name: str) -> Iterator[bool]:
    """Yields whether the lock was taken; when it was, it is held until the block ends."""
    key = lock_key(name)
    with _engine(factory).connect() as connection:
        taken = bool(connection.execute(select(func.pg_try_advisory_lock(key))).scalar())
        connection.commit()
        try:
            yield taken
        finally:
            if taken:
                _release(connection, key)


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
