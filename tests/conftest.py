"""Shared fixtures.

Database tests run against PostgreSQL only (no SQLite stand-in): ``KTS_TEST_DATABASE_URL``, by
default the local Compose database ``kts_test`` (``docker compose up -d postgres``). The dev
password is not a secret: the container listens on 127.0.0.1 only. A missing database **fails**
the database tests, it never skips them.
"""

import os
from collections.abc import Iterator

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, text

from app.core.config import Settings
from app.core.db import SCHEMAS, create_db_engine, database_is_ready, upgrade_database

DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://kts:kts-dev-only@127.0.0.1:55432/kts_test"


def test_settings() -> Settings:
    url = os.environ.get("KTS_TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)
    return Settings(environment="test", database_url=SecretStr(url))


test_settings.__test__ = False  # type: ignore[attr-defined]  # a helper, not a test


def assert_dedicated_test_database(engine: Engine) -> None:
    """Refuse DDL unless the connection is to a database whose name ends in ``_test``."""
    with engine.connect() as connection:
        name = connection.execute(text("SELECT current_database()")).scalar()
    if not isinstance(name, str) or not name.endswith("_test"):
        pytest.fail(
            f"refusing to drop schemas: database {name!r} is not a dedicated *_test database",
            pytrace=False,
        )


def reset_schemas(engine: Engine) -> None:
    assert_dedicated_test_database(engine)
    with engine.begin() as connection:
        for schema in reversed(SCHEMAS):
            connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))


@pytest.fixture(scope="session")
def settings() -> Settings:
    return test_settings()


@pytest.fixture(scope="session")
def migrated_engine(settings: Settings) -> Iterator[Engine]:
    engine = create_db_engine(settings, "migrate")
    if not database_is_ready(engine):
        pytest.fail(
            "PostgreSQL test database is not reachable: start it with "
            "`docker compose up -d postgres` or set KTS_TEST_DATABASE_URL",
            pytrace=False,
        )
    reset_schemas(engine)
    upgrade_database(engine)
    yield engine
    engine.dispose()


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    """A migrated database with empty tables for each test."""
    with migrated_engine.begin() as connection:
        connection.execute(text("TRUNCATE core.job_run RESTART IDENTITY"))
    yield migrated_engine
