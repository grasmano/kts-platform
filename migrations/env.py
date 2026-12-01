"""Alembic environment.

The engine comes from ``app.core.db.alembic_config`` (``config.attributes["engine"]``), so the
database URL with its password never enters the Alembic configuration. The version table lives in
the ``core`` schema, which is created first.
"""

from alembic import context
from sqlalchemy import Engine, text

import app.catalog.models
import app.core.audit.models  # registers core tables on Base.metadata
import app.core.auth.models
import app.core.credentials.models
import app.core.jobs.models
import app.integrations.erply.models
import app.modules.logistics_audit.models
import app.modules.supply_planner.models  # noqa: F401
from app.core.db import CORE_SCHEMA, Base
from app.modules.logistics_audit.db import Base as LogisticsAuditBase

config = context.config


def run_migrations_online() -> None:
    engine = config.attributes.get("engine")
    if not isinstance(engine, Engine):
        raise RuntimeError("run migrations through app.core.db.upgrade_database")
    with engine.connect() as connection:
        connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{CORE_SCHEMA}"'))
        connection.commit()
        context.configure(
            connection=connection,
            # One metadata per declarative base: the core's and each module's (own schema).
            target_metadata=[Base.metadata, LogisticsAuditBase.metadata],
            include_schemas=True,
            version_table_schema=CORE_SCHEMA,
            compare_type=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("offline migrations are not supported")
run_migrations_online()
