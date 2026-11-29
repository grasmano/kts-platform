"""What the port of kts-logistics-auditor into the platform adds (WP3): schema, registrations,
journal, locks and search on PostgreSQL. The business behaviour is covered by the ported tests."""

import threading
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from pydantic import SecretStr
from sqlalchemy import Connection, Engine, create_engine, func, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app import cli as platform_cli
from app.core import errors as core_errors
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.db import Base as CoreBase
from app.core.db import create_db_engine as platform_engine
from app.core.i18n import load_catalog
from app.modules.logistics_audit import audit, locks
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import SCHEMA, Base
from app.modules.logistics_audit.errors import HTTP_STATUS, AppError, ErrorCode
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import (
    ChargeLine,
    ImportFile,
    MoneyTolerance,
    Shipment,
    WeightProfile,
    WeightTolerance,
)
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.services.workflow import check
from tests.conftest import APP_LOGIN, APP_LOGIN_PASSWORD, test_settings
from tests.modules.logistics_audit.builders import standard_invoice, write_workbook
from tests.modules.logistics_audit.db import create_session_factory


@pytest.fixture
def factory(module_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(module_engine)


def test_the_models_match_the_migrated_schema(migrated_engine: Engine) -> None:
    with migrated_engine.connect() as connection:
        context = MigrationContext.configure(
            connection, opts={"include_schemas": True, "compare_type": True}
        )
        # Alembic accepts a sequence of metadata at run time; its stubs say one.
        diff = compare_metadata(context, [CoreBase.metadata, Base.metadata])  # type: ignore[arg-type]
    # Alembic's own version table is not a model.
    assert [item for item in diff if "alembic_version" not in str(item)] == []


def test_every_table_lives_in_the_module_schema() -> None:
    assert {table.schema for table in Base.metadata.sorted_tables} == {SCHEMA}


def test_the_baseline_seeds_the_old_profiles_and_tolerances(
    factory: sessionmaker[Session],
) -> None:
    # Expected values: migrations 0006, 0007, 0010, 0011 and 0019 of kts-logistics-auditor.
    with factory() as session:
        profiles = {p.service_kind: p for p in session.scalars(select(WeightProfile))}
        money = session.scalars(select(MoneyTolerance)).one()
        weight = session.scalars(select(WeightTolerance)).one()
    assert (profiles["domestic"].volumetric_divisor, profiles["domestic"].volumetric_min_kg) == (
        6000,
        Decimal("10"),
    )
    assert profiles["domestic"].parcel_limit_kg is None
    assert (
        profiles["international"].volumetric_divisor,
        profiles["international"].parcel_limit_kg,
    ) == (5000, Decimal("31.5"))
    assert (money.charge_type, money.percent, money.absolute) == (
        None,
        Decimal("10"),
        Decimal("0.50"),
    )
    assert (weight.percent, weight.kg) == (Decimal("10"), Decimal("1"))


def test_the_application_role_writes_module_tables_but_no_ddl(module_engine: Engine) -> None:
    with module_engine.connect() as connection:
        assert connection.execute(text("SELECT current_user")).scalar() == "kts_app"
        connection.execute(
            text(f'UPDATE "{SCHEMA}".weight_tolerance SET kg = kg')  # noqa: S608 (constant)
        )
        with pytest.raises(ProgrammingError):
            connection.execute(text(f'CREATE TABLE "{SCHEMA}".intruder (id int)'))
        connection.rollback()


def test_every_module_code_is_registered_with_texts_in_both_languages() -> None:
    for code in ErrorCode:
        if code.value.startswith("E1"):
            # The four platform codes the module names: the core's own text and status.
            assert core_errors.ErrorCode(code.value).value == code.value
            continue
        assert core_errors.http_status(code) == HTTP_STATUS[code]
        for language in ("ru", "en"):
            view = core_errors.describe(code, language)
            assert view.code == code.value
            assert view.message != f"logistics_audit.error.{code.value}.message"
            assert view.hint != f"logistics_audit.error.{code.value}.hint"


def test_module_texts_are_in_the_platform_catalogue_under_their_prefix() -> None:
    ru, en = load_catalog("ru"), load_catalog("en")
    module_keys = {key for key in ru if key.startswith("logistics_audit.")}
    assert "logistics_audit.error.E2050.message" in module_keys  # ANALYSIS_BUSY, renumbered
    assert module_keys == {key for key in en if key.startswith("logistics_audit.")}


def test_module_actions_go_to_the_platform_journal(factory: sessionmaker[Session]) -> None:
    person = Actor(user_id=7, login="anna", ip="203.0.113.5", request_id="r1")
    with factory.begin() as session:
        audit.record(
            session,
            audit.AuditAction.TARIFF_LOADED,
            audit.Outcome.REJECTED,
            person,
            object_type="tariff",
            details={"error_code": "E2029"},
        )
    with factory() as session:
        entry = session.scalars(select(AuditLog)).one()
        text_ru = audit.describe(entry, "ru")
    assert (entry.module, entry.action, entry.outcome) == (
        "logistics_audit",
        "tariff.loaded",
        "failure",
    )
    assert (entry.actor_user_id, entry.actor_login, entry.ip) == (7, "anna", "203.0.113.5")
    assert entry.details == {"error_code": "E2029"}
    # Written as "failure", told with the module's "rejected" text (no action has both).
    assert text_ru == translate("audit.tariff.loaded.rejected", "ru", error_code="E2029")


def test_a_detail_key_outside_the_whitelist_is_refused(factory: sessionmaker[Session]) -> None:
    with factory.begin() as session, pytest.raises(ValueError, match="not allowed"):
        audit.record(
            session,
            audit.AuditAction.RETENTION_CHANGED,
            audit.Outcome.SUCCESS,
            Actor(user_id=1, login="anna"),
            details={"recipient": "Jan Testowy"},
        )


def test_a_check_already_running_elsewhere_is_reported_busy(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    # Another process holds the analysis lock: the database's lock, not one in memory.
    with locks.attempt(factory, locks.ANALYSIS) as taken:
        assert taken
        with pytest.raises(AppError) as caught:
            check(factory, settings, [1])
    assert caught.value.code is ErrorCode.ANALYSIS_BUSY
    with locks.attempt(factory, locks.ANALYSIS) as taken_again:
        assert taken_again  # released when the block ended


def test_cyrillic_folds_in_the_database_as_the_search_folds_it(module_engine: Engine) -> None:
    # The shipment search lowers the column in PostgreSQL and the needle in Python (R109).
    with module_engine.connect() as connection:
        folded = connection.execute(select(func.lower("ЗАКАЗ-Ёж"))).scalar()
    assert folded == "ЗАКАЗ-Ёж".lower() == "заказ-ёж"


def test_the_platform_cli_runs_the_module_tools(capsys: pytest.CaptureFixture[str]) -> None:
    assert platform_cli.main(["la-tariffs", "list"]) == 0
    assert platform_cli.main(["la-rates", "list"]) == 0
    out = capsys.readouterr().out
    assert translate("cli.tariff.none", "ru") in out
    assert translate("cli.rates.none", "ru") in out


def test_collections_come_in_the_files_order_not_the_databases(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """A rule that takes "the first" line (the fuel band of a disputed weight) takes the
    invoice's first, whatever order PostgreSQL returns rows in (review WP3)."""
    path = write_workbook(tmp_path / "BC00000001.xlsx", standard_invoice())
    imported = import_dpd_invoice(factory, settings, path, path.name)
    with factory() as session:
        # The lines' row numbers reversed: their ids now run against the invoice's order.
        session.execute(
            update(ChargeLine)
            .where(ChargeLine.shipment_id.in_(select(Shipment.id)))
            .values(source_row=100_000 - ChargeLine.source_row)
        )
        session.commit()
        stored = session.get_one(ImportFile, imported.import_file_id)
        for shipment in stored.shipments:
            rows = [line.source_row for line in shipment.charge_lines]
            assert rows == sorted(rows)
            assert [line.id for line in shipment.charge_lines] == sorted(
                (line.id for line in shipment.charge_lines), reverse=True
            ) or len(rows) == 1
        assert [s.source_row for s in stored.shipments] == sorted(
            s.source_row for s in stored.shipments
        )


@pytest.fixture
def short_timeout_engine() -> Iterator[Engine]:
    """The application's connection with a statement timeout of 300 ms instead of 30 s."""
    core = test_settings()
    url = make_url(core.database_url.get_secret_value()).set(
        username=APP_LOGIN, password=APP_LOGIN_PASSWORD
    )
    short = core.model_copy(
        update={
            "database_url": SecretStr(url.render_as_string(hide_password=False)),
            "web_statement_timeout_ms": 300,
        }
    )
    engine = platform_engine(short, "web")
    yield engine
    engine.dispose()


def test_an_import_waits_for_the_lock_longer_than_the_statement_timeout(
    short_timeout_engine: Engine,
) -> None:
    """D-56: an import waits its turn without a limit; the web role's statement timeout must
    not turn the wait into an error (review WP3). The connection gets its timeout back."""
    factory = create_session_factory(short_timeout_engine)
    order: list[str] = []
    with locks.exclusive(factory, locks.IMPORT):
        waiting = threading.Thread(
            target=lambda: _hold(factory, order), name="second-import", daemon=True
        )
        waiting.start()
        time.sleep(1.0)  # over three statement timeouts
        order.append("first done")
    waiting.join(timeout=10)
    assert order == ["first done", "second took the lock"]
    with short_timeout_engine.connect() as connection:
        assert connection.execute(text("SHOW statement_timeout")).scalar() == "300ms"


def _hold(factory: sessionmaker[Session], order: list[str]) -> None:
    with locks.exclusive(factory, locks.IMPORT):
        order.append("second took the lock")


def test_a_lock_not_confirmed_released_takes_its_connection_out_of_the_pool(
    module_engine: Engine,
) -> None:
    """A rollback does not release a session-level lock: a connection whose release is not
    confirmed is closed, so that no pooled connection keeps the module busy (review WP3)."""
    with module_engine.connect() as connection:
        locks._release(connection, locks.lock_key("never-taken"))  # unlock answers false
        assert connection.invalidated


def test_imports_waiting_for_the_lock_leave_the_pool_to_the_one_holding_it(
    migrated_engine: Engine,
) -> None:
    """A pool of two: the holder's lock takes one. Three imports wait; the holder still gets
    the second connection for its own work, again and again (review WP3, cycle 2)."""
    small = create_engine(migrated_engine.url, pool_size=2, max_overflow=0, pool_timeout=1)
    factory = create_session_factory(small)
    done: list[str] = []
    try:
        with locks.exclusive(factory, locks.IMPORT):
            waiting = [
                threading.Thread(target=_hold, args=(factory, done), daemon=True) for _ in range(3)
            ]
            for thread in waiting:
                thread.start()
            for _ in range(5):
                time.sleep(0.2)
                with small.connect() as connection:  # would time out if a waiter held it
                    assert connection.execute(text("SELECT 1")).scalar() == 1
        for thread in waiting:
            thread.join(timeout=20)
        assert done == ["second took the lock"] * 3
    finally:
        small.dispose()


def test_a_lock_try_that_fails_half_way_does_not_go_back_to_the_pool(
    module_engine: Engine, migrated_engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lock taken, the commit failed: the connection is closed, not pooled (cycle 2)."""
    seen: list[Connection] = []
    commit = Connection.commit

    def failing(connection: Connection) -> None:
        seen.append(connection)
        raise OSError("the network went away")

    monkeypatch.setattr(Connection, "commit", failing)
    factory = create_session_factory(module_engine)
    with pytest.raises(OSError), locks.exclusive(factory, locks.IMPORT):
        pass
    monkeypatch.setattr(Connection, "commit", commit)
    assert seen
    # Another session, outside the module's pool, finds the lock free: the session that held it
    # was closed, not pooled (a pooled one would still hold it).
    key = locks.lock_key(locks.IMPORT)
    with migrated_engine.connect() as other:
        assert other.execute(select(func.pg_try_advisory_lock(key))).scalar() is True
        other.execute(select(func.pg_advisory_unlock(key)))
        other.commit()
