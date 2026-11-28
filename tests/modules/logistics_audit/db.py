"""The database functions the ported tests of kts-logistics-auditor call, on PostgreSQL.

The old tests set up a fresh SQLite database per test (``upgrade_database``, ``create_db_engine``).
Here the platform database is migrated once per run and the module's tables are emptied and
reseeded before each test (``conftest.py``); these functions hand out that database, so the
ported tests keep their own fixtures unchanged.
"""

from typing import Any

from sqlalchemy import Connection, Engine, select, table, text

from app.core.db import create_session_factory, session_scope
from app.modules.logistics_audit.db import SCHEMA, Base

__all__ = [
    "create_db_engine",
    "create_session_factory",
    "database_dump",
    "session_scope",
    "upgrade_database",
]

CURRENT: dict[str, Engine] = {}


def create_db_engine(_settings: Any) -> Engine:
    """The application's connection (login kts_web acting as kts_app), as on the server."""
    return CURRENT["engine"]


def upgrade_database(_settings: Any) -> None:
    """Nothing to do: the database is migrated and the module's tables are clean already."""


def database_dump(connection: Connection) -> str:
    """Every row the module can write, as text: its own tables and the platform journal. Stands
    in for SQLite's ``iterdump`` in the tests that no personal data is stored (R021i)."""
    parts: list[str] = []
    sources = [(SCHEMA, item.name) for item in Base.metadata.sorted_tables]
    sources.append(("core", "audit_log"))
    for schema, name in sources:
        source = table(name, schema=schema).alias("t")
        rows = select(text("row_to_json(t)::text")).select_from(source)
        parts.extend(str(row) for row in connection.execute(rows).scalars())
    return "\n".join(parts)
