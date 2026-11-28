"""Fixtures for the tests ported from kts-logistics-auditor (WP3).

- ``settings``: the module's settings, every folder in the test's own temporary directory.
- Before each test the module's tables and the journal are emptied and the rows the baseline
  migration seeds (weight profiles, default tolerances) are put back as migrated.
- The services connect as the application does on the server: login kts_web, role kts_app.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr
from sqlalchemy import Engine, MetaData, func, insert, select, text
from sqlalchemy.engine import make_url

from app.core.db import create_db_engine as platform_engine
from app.core.db import create_session_factory
from app.modules import logistics_audit
from app.modules.logistics_audit import rates_cli, tariff_cli
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import SCHEMA, Base
from tests.conftest import APP_LOGIN, APP_LOGIN_PASSWORD, test_settings
from tests.modules.logistics_audit import db

logistics_audit.register()

SEEDED = ("weight_profile", "money_tolerance", "weight_tolerance")


@pytest.fixture(scope="session")
def module_engine(migrated_engine: Engine) -> Iterator[Engine]:
    core = test_settings()
    url = make_url(core.database_url.get_secret_value()).set(
        username=APP_LOGIN, password=APP_LOGIN_PASSWORD
    )
    app_settings = core.model_copy(
        update={"database_url": SecretStr(url.render_as_string(hide_password=False))}
    )
    engine = platform_engine(app_settings, "web")
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def seeded_rows(migrated_engine: Engine) -> dict[str, list[dict[str, Any]]]:
    """The rows of the seeded tables right after migration."""
    tables = MetaData(schema=SCHEMA)
    tables.reflect(migrated_engine, only=SEEDED)
    with migrated_engine.connect() as connection:
        return {
            name: [
                dict(row._mapping)
                for row in connection.execute(select(tables.tables[f"{SCHEMA}.{name}"]))
            ]
            for name in SEEDED
        }


@pytest.fixture(autouse=True)
def clean_module(
    migrated_engine: Engine, module_engine: Engine, seeded_rows: dict[str, list[dict[str, Any]]]
) -> Iterator[None]:
    names = ", ".join(f'"{SCHEMA}"."{table.name}"' for table in Base.metadata.sorted_tables)
    tables = MetaData(schema=SCHEMA)
    tables.reflect(migrated_engine, only=SEEDED)
    with migrated_engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {names}, core.audit_log RESTART IDENTITY CASCADE"))
        for name, rows in seeded_rows.items():
            if rows:
                connection.execute(insert(tables.tables[f"{SCHEMA}.{name}"]), rows)
        for name in SEEDED:  # identities continue after the seeded ids
            table = tables.tables[f"{SCHEMA}.{name}"]
            following = select(func.coalesce(func.max(table.c.id), 0) + 1).scalar_subquery()
            sequence = func.pg_get_serial_sequence(f"{SCHEMA}.{name}", "id")
            connection.execute(select(func.setval(sequence, following, False)))
    db.CURRENT["engine"] = module_engine
    yield
    db.CURRENT.pop("engine", None)


@pytest.fixture(autouse=True)
def cli_on_test_database(monkeypatch: pytest.MonkeyPatch, module_engine: Engine) -> None:
    """The module's command-line tools open the test database."""
    for cli in (tariff_cli, rates_cli):
        monkeypatch.setattr(
            cli, "open_factory", lambda: (create_session_factory(module_engine), lambda: None)
        )


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, rates_dir=tmp_path / "rates")
