"""The reference analysis and the comparison of two analyses, verdict by verdict (R072, R085).

A person marks an analysis they have checked as the reference; a later analysis, run after a new
price-list version or a new rate, is compared with it, and every verdict that changed is listed
with what it was and what it is. Verdicts are matched by what they judge — invoice, shipment,
rule and invoice line — not by database ids, so the comparison survives a new import.

A domestic shipment has two shipment verdicts, weight and base price: the technical limit
belongs to the international profile only (R063, migration 0007), and without its charge a
domestic shipment gets no verdict of that rule.

The synthetic list is ``standard_tariff_rules``: (10; 31.5] kg at 26.50 less 33 %, 17.76 rounded
half up. A later version from 1 August prices the band at 30.00 less 33 %, 20.10. Fictional.
"""

from collections.abc import Iterator, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.models import AnalysisRun
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.services.reference import (
    Verdict,
    compare_runs,
    compare_with_reference,
    mark_reference,
)
from app.modules.logistics_audit.services.surcharges import add_surcharge_rate
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff
from tests.modules.logistics_audit.builders import (
    band,
    detail,
    header,
    standard_tariff_rules,
    write_tariff_csv,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    settings.ensure_directories()
    upgrade_database(settings)
    db = create_db_engine(settings)
    yield db
    db.dispose()


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


def price_list(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    rules: list[dict[str, str]],
    **version: str,
) -> None:
    path = write_tariff_csv(tmp_path / f"{version.get('label', 'list')}.csv", rules, **version)
    activate_tariff(factory, settings, load_tariff(factory, settings, path).version_id)


def domestic(
    consignment: str, price: float, lines: Sequence[tuple[str, float]] = ()
) -> list[dict[str, Any]]:
    total = round(price + sum(amount for _, amount in lines), 2)
    rows = [header(consignment, "Domestic services", price, total, weight=12.5, destination="WA2")]
    rows += [detail(consignment, service, amount) for service, amount in lines]
    return rows


def invoice(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    rows: list[dict[str, Any]],
    name: str = "invoice.xlsx",
    number: str = "BC00000001",
) -> None:
    for row in rows:
        row["Invoice_No"] = number
    path = write_workbook(tmp_path / name, rows)
    import_dpd_invoice(factory, settings, path, path.name)


def test_r072_the_same_analysis_twice_changes_nothing(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path, standard_tariff_rules())
    invoice(factory, settings, tmp_path, domestic("8000000000001", 17.76))
    first = run_analysis(factory, settings)
    second = run_analysis(factory, settings)
    with factory() as session:
        comparison = compare_runs(session, first, second)
    assert comparison.changes == []
    # Weight and base price of the one shipment.
    assert comparison.unchanged == 2


def test_r072_a_new_version_shows_which_verdicts_it_changed(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path, standard_tariff_rules())
    invoice(
        factory,
        settings,
        tmp_path,
        domestic("8000000000002", 17.76) + domestic("8000000000003", 10.00),
    )
    before = run_analysis(factory, settings)
    later = [
        band("0", "2", "20.00", "50", "10.00"),
        band("2", "10", "24.00", "50", "12.00"),
        band("10", "31.5", "30.00", "33", "20.10"),
    ]
    price_list(factory, settings, tmp_path, later, label="TEST-DOMESTIC-B", valid_from="2026-08-01")
    after = run_analysis(factory, settings)
    with factory() as session:
        comparison = compare_runs(session, before, after)
    changes = sorted(
        (change.key.consignment_no, change.key.rule, change.key.line, change.before, change.after)
        for change in comparison.changes
    )
    assert changes == [
        (
            "8000000000002",
            "base_price",
            None,
            Verdict("OK", "ok", Decimal("17.76")),
            Verdict("UNDERCHARGE", "undercharge", Decimal("20.10")),
        ),
        # Invoiced below the list both times: the status stays, the expected amount moves.
        (
            "8000000000003",
            "base_price",
            None,
            Verdict("UNDERCHARGE", "undercharge", Decimal("17.76")),
            Verdict("UNDERCHARGE", "undercharge", Decimal("20.10")),
        ),
    ]
    # The weight verdicts of both shipments.
    assert comparison.unchanged == 2
    assert (comparison.versions_before, comparison.versions_after) == (
        ["TEST-DOMESTIC-A"],
        ["TEST-DOMESTIC-B"],
    )


def test_r072_line_verdicts_are_matched_line_by_line(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Two energy lines of one shipment: each parcel's line is its own verdict."""
    price_list(factory, settings, tmp_path, standard_tariff_rules())
    rows = domestic(
        "8000000000004",
        17.76,
        [("Energy fee||8000000000004", 0.72), ("Energy fee||8000000000005", 0.72)],
    )
    rows[0]["No_of_parcels"] = 2
    invoice(factory, settings, tmp_path, rows)
    before = run_analysis(factory, settings)
    add_surcharge_rate(
        factory,
        settings,
        service_kind="domestic",
        charge_type="Energy fee",
        valid_from=date(2026, 8, 1),
        valid_to=date(2026, 8, 31),
        amount=Decimal("0.72"),
        currency="PLN",
        source="test reference, fictional",
    )
    after = run_analysis(factory, settings)
    with factory() as session:
        comparison = compare_runs(session, before, after)
    assert sorted(
        (change.key.line, change.before, change.after) for change in comparison.changes
    ) == [
        (
            "Energy fee||8000000000004",
            Verdict("MISSING_TARIFF", "no_rate", None),
            Verdict("OK", "ok", Decimal("0.72")),
        ),
        (
            "Energy fee||8000000000005",
            Verdict("MISSING_TARIFF", "no_rate", None),
            Verdict("OK", "ok", Decimal("0.72")),
        ),
    ]


def test_r072_a_verdict_only_one_analysis_has_is_listed_with_nothing_on_the_other_side(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path, standard_tariff_rules())
    invoice(factory, settings, tmp_path, domestic("8000000000006", 17.76))
    before = run_analysis(factory, settings)
    invoice(
        factory,
        settings,
        tmp_path,
        domestic("8000000000007", 17.76),
        name="second.xlsx",
        number="BC00000002",
    )
    after = run_analysis(factory, settings)
    with factory() as session:
        comparison = compare_runs(session, before, after)
    assert sorted(
        (change.key.invoice_no, change.key.rule, change.before is None, change.after is not None)
        for change in comparison.changes
    ) == [
        ("BC00000002", "base_price", True, True),
        ("BC00000002", "weight", True, True),
    ]
    assert comparison.unchanged == 2


# --- the reference ---------------------------------------------------------------------------


def test_r072_marked_analysis_is_the_reference_later_ones_are_compared_with(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path, standard_tariff_rules())
    invoice(factory, settings, tmp_path, domestic("8000000000008", 17.76))
    first = run_analysis(factory, settings)
    with factory() as session:
        assert compare_with_reference(session, first) is None
    mark_reference(factory, settings, first)
    second = run_analysis(factory, settings)
    with factory() as session:
        comparison = compare_with_reference(session, second)
    assert comparison is not None
    assert (comparison.base_run_id, comparison.other_run_id, comparison.changes) == (
        first,
        second,
        [],
    )


def test_r072_one_reference_per_carrier_and_every_mark_is_journaled(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path, standard_tariff_rules())
    invoice(factory, settings, tmp_path, domestic("8000000000009", 17.76))
    first = run_analysis(factory, settings)
    second = run_analysis(factory, settings)
    mark_reference(factory, settings, first)
    mark_reference(factory, settings, second)
    with factory() as session:
        marked = [
            run.id for run in session.scalars(select(AnalysisRun).where(AnalysisRun.is_reference))
        ]
        journal = [
            (entry.object_id, entry.outcome)
            for entry in session.scalars(
                select(AuditLog).where(AuditLog.action == "analysis.reference_marked")
            )
        ]
    assert marked == [second]
    assert journal == [(str(first), "success"), (str(second), "success")]


def test_r072_marking_an_unknown_analysis_is_refused(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    with pytest.raises(AppError) as caught:
        mark_reference(factory, settings, 999)
    assert caught.value.code is ErrorCode.NOT_FOUND
