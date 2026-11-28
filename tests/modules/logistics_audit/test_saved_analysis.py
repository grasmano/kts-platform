"""The saved-analysis skeleton (R085, R097): what an analysis keeps, and what may be deleted.

Moved here from the tests of the watched folders when the folders were removed (S03); they were
never about the folders. Expected values are written out by hand from tests/builders.py.
"""

from collections.abc import Iterator
from datetime import UTC, date
from pathlib import Path

import pytest
from sqlalchemy import Engine, delete
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

import app.modules.logistics_audit.services.imports as imports
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.models import AnalysisRun, ImportFile, TariffVersion
from tests.modules.logistics_audit.builders import standard_invoice, write_workbook
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    settings.ensure_directories()
    upgrade_database(settings)
    # The application engine: foreign keys are enforced, as in the running program.
    db = create_db_engine(settings)
    yield db
    db.dispose()


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


def tariff(service_kind: str, label: str) -> TariffVersion:
    return TariffVersion(
        carrier="dpd",
        service_kind=service_kind,
        label=label,
        valid_from=date(2026, 9, 1),
        status="active",
        format_version=1,
        rounding="half_up",
        source_name="fictional-price-list.pdf",
        source_sha256="0" * 64,
        prepared_by="local-operator",
        prepared_on=date(2026, 9, 24),
        csv_sha256=f"{service_kind}-{label}".ljust(64, "0"),
    )


def test_r085_saved_analysis_keeps_its_date_inputs_and_price_list_versions(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    invoice = imports.import_dpd_invoice(
        factory, settings, write_workbook(tmp_path / "i.xlsx", standard_invoice()), "i.xlsx"
    )
    with factory() as session:
        run = AnalysisRun(
            carrier="dpd",
            actor=settings.actor.login,
            inputs=[session.get_one(ImportFile, invoice.import_file_id)],
            tariff_versions=[tariff("domestic", "2026-09"), tariff("international", "2026-09")],
        )
        session.add(run)
        session.commit()
        run_id = run.id
    with factory() as session:
        saved = session.get_one(AnalysisRun, run_id)
        assert saved.performed_at.tzinfo is UTC
        assert [item.id for item in saved.inputs] == [invoice.import_file_id]
        assert sorted(item.service_kind for item in saved.tariff_versions) == [
            "domestic",
            "international",
        ]


def test_r097_deleting_an_import_drops_it_from_saved_analyses(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    invoice = imports.import_dpd_invoice(
        factory, settings, write_workbook(tmp_path / "i.xlsx", standard_invoice()), "i.xlsx"
    )
    with factory() as session:
        run = AnalysisRun(
            carrier="dpd",
            actor=settings.actor.login,
            inputs=[session.get_one(ImportFile, invoice.import_file_id)],
        )
        session.add(run)
        session.commit()
        run_id = run.id
    with factory() as session:
        session.execute(delete(ImportFile).where(ImportFile.id == invoice.import_file_id))
        session.commit()
    with factory() as session:
        assert session.get_one(AnalysisRun, run_id).inputs == []


def test_r085_price_list_version_used_by_an_analysis_cannot_be_deleted(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    with factory() as session:
        version = tariff("domestic", "2026-09")
        session.add(
            AnalysisRun(carrier="dpd", actor=settings.actor.login, tariff_versions=[version])
        )
        session.commit()
        version_id = version.id
    with factory() as session, pytest.raises(IntegrityError):
        session.execute(delete(TariffVersion).where(TariffVersion.id == version_id))
        session.commit()
