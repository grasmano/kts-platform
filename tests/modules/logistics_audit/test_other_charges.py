"""A verdict on every invoice line that no price check covers (R013, R072, R080, R005).

After the base price, the surcharges, the fixed fees and the zone fee, some lines have no rule
to be priced by: a charge the catalogue does not know, and known charges whose price depends on
what the files do not hold. None of them may pass silently. Every line of an audited shipment
but its header ends with exactly one line verdict.

Amounts are fictional (R104).
"""

from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import AuditResult, ChargeLine
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.services.other_charges import OtherReason
from tests.modules.logistics_audit.builders import detail, header, write_workbook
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


def shipment(consignment: str, lines: list[tuple[str, float]]) -> list[dict[str, Any]]:
    total = round(20.00 + sum(amount for _, amount in lines), 2)
    rows = [header(consignment, "Forwarding services", 20.00, total, weight=12.5)]
    rows += [detail(consignment, service, amount) for service, amount in lines]
    return rows


def run(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, rows: list[dict[str, Any]]
) -> list[tuple[str, str, str, str, dict[str, Any]]]:
    """Every line verdict of one analysis: line, rule, status, reason, params."""
    path = write_workbook(tmp_path / "invoice.xlsx", rows)
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        return [
            (line, result.rule, result.status, result.reason, result.params)
            for result, line in session.execute(
                select(AuditResult, ChargeLine.raw_description)
                .join(ChargeLine, AuditResult.charge_line_id == ChargeLine.id)
                .where(AuditResult.analysis_run_id == run_id)
                .order_by(ChargeLine.source_row)
            ).all()
        ]


def other(found: list[tuple[str, str, str, str, dict[str, Any]]]) -> list[tuple[str, str, str]]:
    return [
        (line, status, reason) for line, rule, status, reason, _ in found if rule == "other_charge"
    ]


def test_r013_unknown_charge_is_flagged_by_name(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    found = run(factory, settings, tmp_path, shipment("7000000000001", [("Mystery fee", 3.00)]))
    assert other(found) == [("Mystery fee", "UNKNOWN_CHARGE", "unknown_charge")]
    assert found[0][4] == {"charge": "Mystery fee"}


def test_r080_protection_depends_on_a_declared_value_the_files_do_not_hold(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    polish = "Dodatkowa ochrona ubezpieczeniowa (5 000 zł - 20 000 zł)"
    rows = shipment("7000000000002", [("Additional protection", 4.00), (polish, 9.00)])
    found = run(factory, settings, tmp_path, rows)
    assert other(found) == [
        ("Additional protection", "MISSING_TARIFF", "declared_value"),
        (polish, "MISSING_TARIFF", "declared_value"),
    ]
    # The Polish name is the same service under another name.
    assert found[1][4] == {"charge": polish, "service": "Additional protection"}


def test_r080_domestic_volume_payment_depends_on_the_shipped_share(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = shipment("7000000000003", [("Additional payment for Domestic services", 1.00)])
    assert other(run(factory, settings, tmp_path, rows)) == [
        ("Additional payment for Domestic services", "MISSING_TARIFF", "shipped_volume")
    ]


@pytest.mark.parametrize("charge", ["DPD guarantee", "Non-standard parcel"])
def test_r080_known_charge_without_a_price_rule_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, charge: str
) -> None:
    found = run(factory, settings, tmp_path, shipment("7000000000004", [(charge, 2.00)]))
    assert other(found) == [(charge, "MISSING_TARIFF", "no_price_rule")]


def test_r072_every_line_but_the_header_gets_exactly_one_line_verdict(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    lines = [
        ("Road fee||7000000000005", 0.41),
        ("Energy fee||7000000000005", 0.72),
        ("Fuel fee 0-20 kg||7000000000005", 1.93),
        ("Security charge", 2.30),
        ("Exceeding the technical limitations||7000000000005", 6.00),
        ("Zone fee", 9.99),
        ("Additional protection", 4.00),
        ("Mystery fee", 3.00),
    ]
    found = run(factory, settings, tmp_path, shipment("7000000000005", lines))
    assert Counter(line for line, *_ in found) == {service: 1 for service, _ in lines}
    assert {line: rule for line, rule, *_ in found} == {
        "Road fee||7000000000005": "surcharge",
        "Energy fee||7000000000005": "surcharge",
        "Fuel fee 0-20 kg||7000000000005": "surcharge",
        "Security charge": "line_price",
        "Exceeding the technical limitations||7000000000005": "line_price",
        "Zone fee": "line_price",
        "Additional protection": "other_charge",
        "Mystery fee": "other_charge",
    }


def test_r015_pickup_requests_get_no_line_verdict(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [
        header(
            "P7600000002",
            "Domestic services",
            0,
            15,
            weight=1,
            parcels=0,
            destination=None,
            remarks1="ZLEC_00002",
        ),
        detail("P7600000002", "Ineffective collection", 15.00),
    ]
    assert run(factory, settings, tmp_path, rows) == []


@pytest.mark.parametrize("reason", list(OtherReason))
def test_r045_every_other_charge_reason_has_a_text(reason: OtherReason) -> None:
    key = f"result.other_charge.{reason.value}"
    assert translate(key, "ru") != key
    assert translate(key, "en") != key
