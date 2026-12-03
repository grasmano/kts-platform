"""Shared fixtures.

Database tests run against PostgreSQL only (no SQLite stand-in): ``KTS_TEST_DATABASE_URL``, by
default the local Compose database ``kts_test`` (``docker compose up -d postgres``). The dev
password is not a secret: the container listens on 127.0.0.1 only. A missing database **fails**
the database tests, it never skips them.
"""

import os
from collections.abc import Iterator

import psycopg
import pytest
from psycopg import sql
from pydantic import SecretStr
from sqlalchemy import Engine, text

from app.core.config import Settings
from app.core.db import SCHEMAS, create_db_engine, database_is_ready, upgrade_database
from app.core.security.totp import new_key

DEFAULT_TEST_DATABASE_URL = "postgresql+psycopg://kts:kts-dev-only@127.0.0.1:55432/kts_test"
# The application's own login: not a superuser, a member of kts_app (SECURITY_BASELINE §9).
APP_LOGIN = "kts_web"
# The same cluster serves the dev database: the login shares the dev password (not a secret).
APP_LOGIN_PASSWORD = os.environ.get("KTS_DEV_APP_DB_PASSWORD", "kts-app-dev-only")


# A throwaway key ring for tests only: two versions, "t2" current, "t1" readable (rotation).
TEST_TOTP_KEYS = f"t2:{new_key()},t1:{new_key()}"
# The same for integration credentials (D-64): a key ring of its own.
TEST_SECRET_KEYS = f"s2:{new_key()},s1:{new_key()}"
TEST_ORIGIN = "https://testserver"


def test_settings(**overrides: object) -> Settings:
    url = os.environ.get("KTS_TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL)
    values: dict[str, object] = {
        "environment": "test",
        "database_url": SecretStr(url),
        "totp_keys": SecretStr(TEST_TOTP_KEYS),
        "secret_keys": SecretStr(TEST_SECRET_KEYS),
        "public_origin": TEST_ORIGIN,
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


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
def migrated_engine() -> Iterator[Engine]:
    # Not the ``settings`` fixture: a module's tests may define their own ``settings``.
    engine = create_db_engine(test_settings(), "migrate")
    if not database_is_ready(engine):
        pytest.fail(
            "PostgreSQL test database is not reachable: start it with "
            "`docker compose up -d postgres` or set KTS_TEST_DATABASE_URL",
            pytrace=False,
        )
    reset_schemas(engine)
    upgrade_database(engine)
    with engine.begin() as connection:
        exists = connection.scalar(
            text("SELECT 1 FROM pg_roles WHERE rolname = :n"), {"n": APP_LOGIN}
        )
        if not exists:
            # DDL takes no bind parameters: the password goes in as a literal quoted by the
            # driver, so a quote or backslash in it is safe.
            statement = sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE kts_app").format(
                sql.Identifier(APP_LOGIN), sql.Literal(APP_LOGIN_PASSWORD)
            )
            driver = connection.connection.driver_connection
            assert isinstance(driver, psycopg.Connection)
            driver.execute(statement)
    yield engine
    engine.dispose()


@pytest.fixture
def engine(migrated_engine: Engine) -> Iterator[Engine]:
    """A migrated database with empty tables for each test."""
    with migrated_engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE core.job_run, core.app_user, core.user_session, core.user_role, "
                "core.auth_token, core.recovery_code, core.login_attempt, core.rate_event, "
                "core.audit_log, core.setting_version, core.integration_credential, "
                "catalog.warehouse, catalog.brand, catalog.product_group, "
                "catalog.product_category, "
                "catalog.supplier, catalog.product, catalog.warehouse_role, "
                "catalog.document_type_class, supply_planner.manufacturer, "
                "supply_planner.manufacturer_version, supply_planner.container_type, "
                "supply_planner.container_type_version, supply_planner.factory, "
                "supply_planner.factory_version, supply_planner.factory_calendar_version, "
                "supply_planner.port, supply_planner.port_version, supply_planner.route, "
                "supply_planner.route_version, supply_planner.recalc_request, "
                "supply_planner.sku, supply_planner.sku_version, supply_planner.sku_warehouse, "
                "supply_planner.sku_warehouse_version, supply_planner.freight_rate, "
                "supply_planner.freight_rate_version, supply_planner.holding_rate, "
                "supply_planner.holding_rate_version, supply_planner.exchange_rate, "
                "supply_planner.exchange_rate_version, supply_planner.sales_line_mark, "
                "supply_planner.sales_line_mark_version, supply_planner.outage, "
                "supply_planner.outage_version, supply_planner.manual_plan, "
                "supply_planner.manual_plan_version, supply_planner.override, "
                "supply_planner.override_version, supply_planner.confirmed_need, "
                "supply_planner.confirmed_need_version, supply_planner.need_link, "
                "supply_planner.need_link_version, supply_planner.allocation, "
                "supply_planner.allocation_version, supply_planner.manual_inbound, "
                "supply_planner.manual_inbound_version, supply_planner.business_rule, "
                "supply_planner.business_rule_version, supply_planner.planning_run, "
                "supply_planner.planning_result, "
                "supply_planner.supply_order, supply_planner.supply_order_version, "
                "supply_planner.supply_order_line, supply_planner.supply_order_container, "
                "erply.raw_record, erply.sync_run, "
                "erply.sync_error, erply.dataset_freshness, erply.stock_state, "
                "erply.stock_history, "
                "erply.sales_line, erply.purchase_line, erply.account_state, erply.pending_change "
                "RESTART IDENTITY CASCADE"
            )
        )
        # The one legal entity is created by the migration and kept; its names go (CAT-01).
        connection.execute(text("TRUNCATE catalog.legal_entity_name RESTART IDENTITY"))
    yield migrated_engine
