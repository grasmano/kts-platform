"""Migrations on PostgreSQL: schemas, the job journal, downgrade and upgrade again."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect, text

from app.core.config import Settings
from app.core.db import SCHEMAS, downgrade_database, upgrade_database
from app.main import create_app

pytestmark = pytest.mark.db


def existing_schemas(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT nspname FROM pg_namespace")).scalars().all()
    return set(rows)


def test_upgrade_creates_every_module_schema(engine: Engine) -> None:
    assert set(SCHEMAS) <= existing_schemas(engine)


def test_version_table_and_job_journal_live_in_core(engine: Engine) -> None:
    tables = set(inspect(engine).get_table_names(schema="core"))
    assert {"alembic_version", "job_run"} <= tables


def test_downgrade_to_base_and_upgrade_again(migrated_engine: Engine) -> None:
    downgrade_database(migrated_engine, "base")
    remaining = existing_schemas(migrated_engine)
    assert not ({"erply", "catalog", "logistics_audit", "supply_planner", "pricing"} & remaining)
    assert "job_run" not in inspect(migrated_engine).get_table_names(schema="core")
    upgrade_database(migrated_engine)
    assert set(SCHEMAS) <= existing_schemas(migrated_engine)


def test_session_runs_in_utc_with_limits(settings: Settings) -> None:
    from app.core.db import create_db_engine

    web = create_db_engine(settings, "web")
    try:
        with web.connect() as connection:
            assert connection.execute(text("SHOW timezone")).scalar() == "UTC"
            assert connection.execute(text("SHOW statement_timeout")).scalar() == "30s"
            assert (
                connection.execute(text("SHOW idle_in_transaction_session_timeout")).scalar()
                == "1min"
            )
    finally:
        web.dispose()


def test_readyz_with_database_is_ready(settings: Settings, engine: Engine) -> None:
    with TestClient(create_app(settings, engine)) as client:
        response = client.get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_schema_reset_refuses_a_database_not_named_test(settings: Settings) -> None:
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url

    from tests.conftest import assert_dedicated_test_database

    # The maintenance database "postgres" exists on every server, in CI as well. Only the
    # database name changes; host, credentials and query parameters stay.
    url = (
        make_url(settings.database_url.get_secret_value())
        .set(database="postgres")
        .difference_update_query(["dbname"])  # psycopg would let ?dbname= win over the path
    )
    other = create_engine(url)
    try:
        with pytest.raises(pytest.fail.Exception, match="not a dedicated"):
            assert_dedicated_test_database(other)
    finally:
        other.dispose()
