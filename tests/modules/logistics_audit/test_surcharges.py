"""Surcharges by period and a verdict on every surcharge line of the invoice (R073, R080, R102).

Fuel, energy and road fees are not in any offer ("according to the table on dpd.com.pl", question
6). Their rates live in a dated reference; while it is empty every such line is MISSING_TARIFF,
never guessed. The only kind of rate so far is a fixed amount per invoice line: on the August
invoice energy and road fees are one amount throughout, while the fuel formula is still unknown.

All amounts here are fictional (R104) and every expected value is written out by hand.
"""

from collections.abc import Iterator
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
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import AuditResult, ChargeLine, Shipment, SurchargeRate
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.services.surcharges import SurchargeReason, add_surcharge_rate
from app.modules.logistics_audit.services.tolerances import set_tolerance
from tests.modules.logistics_audit.builders import detail, header, write_workbook
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

AUGUST = date(2026, 8, 1)
AUGUST_END = date(2026, 8, 31)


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


def domestic(
    consignment: str, *lines: tuple[str, float], parcels: int = 1, day: int = 20
) -> list[dict[str, Any]]:
    """A domestic shipment on ``day`` August 2026 with its detail lines; totals add up."""
    base = 20.00
    total = round(base + sum(amount for _, amount in lines), 2)
    rows = [
        header(
            consignment,
            "Domestic services",
            base,
            total,
            weight=12.5,
            parcels=parcels,
            destination="WA2",
            day=day,
        )
    ]
    rows += [detail(consignment, service, amount) for service, amount in lines]
    return rows


def rate(
    factory: sessionmaker[Session],
    settings: Settings,
    charge: str,
    amount: str,
    *,
    kind: str = "domestic",
    start: date = AUGUST,
    end: date = AUGUST_END,
    currency: str = "PLN",
) -> int:
    return add_surcharge_rate(
        factory,
        settings,
        service_kind=kind,
        charge_type=charge,
        valid_from=start,
        valid_to=end,
        amount=Decimal(amount),
        currency=currency,
        source="test reference, fictional",
    )


def analyse(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, rows: list[dict[str, Any]]
) -> list[tuple[str, str, str, Decimal | None, dict[str, Any]]]:
    """Surcharge verdicts of one analysis: line, status, reason, expected, params."""
    path = write_workbook(tmp_path / "invoice.xlsx", rows)
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        found = session.execute(
            select(AuditResult, ChargeLine.raw_description)
            .join(ChargeLine, AuditResult.charge_line_id == ChargeLine.id)
            .where(AuditResult.analysis_run_id == run_id)
            .where(AuditResult.rule == "surcharge")
            .order_by(ChargeLine.source_row)
        ).all()
        return [
            (line, result.status, result.reason, result.expected, result.params)
            for result, line in found
        ]


# --- the verdict per line --------------------------------------------------------------------


def test_r073_empty_reference_leaves_every_surcharge_line_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = domestic(
        "3000000000001",
        ("Road fee||3000000000001", 0.41),
        ("Energy fee||3000000000001", 0.72),
        ("Fuel fee 0-20 kg||3000000000001", 1.93),
        ("Collection order", 5.00),
    )
    found = analyse(factory, settings, tmp_path, rows)
    assert [(line, status, reason) for line, status, reason, _, _ in found] == [
        ("Road fee||3000000000001", "MISSING_TARIFF", "no_rate"),
        ("Energy fee||3000000000001", "MISSING_TARIFF", "no_rate"),
        ("Fuel fee 0-20 kg||3000000000001", "MISSING_TARIFF", "no_rate"),
    ]
    assert found[0][4] == {
        "charge": "Road fee",
        "service_kind": "domestic",
        "day": "2026-08-20",
    }


def test_r073_every_parcel_line_gets_its_own_verdict(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Two parcels, two energy lines: surcharges are charged per parcel (D17)."""
    rate(factory, settings, "Energy fee", "0.72")
    rows = domestic(
        "3000000000002",
        ("Energy fee||3000000000002", 0.72),
        ("Energy fee||3000000000003", 0.72),
        parcels=2,
    )
    found = analyse(factory, settings, tmp_path, rows)
    assert [(line, status, expected) for line, status, _, expected, _ in found] == [
        ("Energy fee||3000000000002", "OK", Decimal("0.72")),
        ("Energy fee||3000000000003", "OK", Decimal("0.72")),
    ]


def test_r073_amount_of_the_period_is_expected_and_explained(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rate(factory, settings, "Road fee", "0.41")
    [(_, status, reason, expected, params)] = analyse(
        factory, settings, tmp_path, domestic("3000000000004", ("Road fee||3000000000004", 0.41))
    )
    assert (status, reason, expected) == ("OK", "ok", Decimal("0.41"))
    assert params["start"] == "2026-08-01" and params["end"] == "2026-08-31"
    assert (params["actual"], params["expected"], params["charge"]) == ("0.41", "0.41", "Road fee")
    assert params["source"] == "test reference, fictional"


@pytest.mark.parametrize(
    ("invoiced", "status", "reason"),
    [(0.91, "OVERCHARGE", "overcharge"), (0.21, "UNDERCHARGE", "undercharge")],
)
def test_r102_line_beyond_the_tolerance_is_flagged_both_ways(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    invoiced: float,
    status: str,
    reason: str,
) -> None:
    """Expected 0.41: 0.50 apart is within 0.50 PLN but far beyond 10 %, and either flags."""
    rate(factory, settings, "Road fee", "0.41")
    [(_, found_status, found_reason, _, params)] = analyse(
        factory,
        settings,
        tmp_path,
        domestic("3000000000005", ("Road fee||3000000000005", invoiced)),
    )
    assert (found_status, found_reason) == (status, reason)
    assert (params["difference"], params["percent"]) == (
        "0.50" if invoiced > 0.41 else "0.20",
        "122.0" if invoiced > 0.41 else "48.8",
    )


def test_r082_override_for_the_charge_decides_its_line(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """0.02 over 0.41 is 4.9 %: fine globally, flagged by a 1 % / 0.01 PLN override."""
    rate(factory, settings, "Road fee", "0.41")
    set_tolerance(factory, settings, "Road fee", Decimal("1"), Decimal("0.01"))
    [(_, status, _, _, params)] = analyse(
        factory, settings, tmp_path, domestic("3000000000006", ("Road fee||3000000000006", 0.43))
    )
    assert status == "OVERCHARGE"
    assert params["tolerance_charge"] == "Road fee"


def test_r073_period_bounds_are_both_included(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rate(factory, settings, "Road fee", "0.41", start=date(2026, 8, 1), end=date(2026, 8, 15))
    rows = (
        domestic("3000000000007", ("Road fee||3000000000007", 0.41), day=1)
        + domestic("3000000000008", ("Road fee||3000000000008", 0.41), day=15)
        + domestic("3000000000009", ("Road fee||3000000000009", 0.41), day=16)
    )
    found = analyse(factory, settings, tmp_path, rows)
    assert [(status, reason) for _, status, reason, _, _ in found] == [
        ("OK", "ok"),
        ("OK", "ok"),
        ("MISSING_TARIFF", "no_rate"),
    ]


def test_r068_period_is_chosen_by_the_service_date(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Sent on 15 August, serviced on the 16th: the period of the service day applies."""
    rate(factory, settings, "Road fee", "0.41", start=date(2026, 8, 16), end=date(2026, 8, 31))
    rows = domestic("3000000000010", ("Road fee||3000000000010", 0.41), day=15)
    rows[0]["Service_Date"] = rows[0]["Service_Date"].replace(day=16)
    [(_, status, _, _, params)] = analyse(factory, settings, tmp_path, rows)
    assert (status, params["day"]) == ("OK", "2026-08-16")


def test_r073_rate_of_the_other_kind_of_delivery_does_not_apply(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rate(factory, settings, "Road fee", "0.41", kind="international")
    [(_, status, reason, _, _)] = analyse(
        factory, settings, tmp_path, domestic("3000000000011", ("Road fee||3000000000011", 0.41))
    )
    assert (status, reason) == ("MISSING_TARIFF", "no_rate")


def test_r074i_rate_in_euro_is_not_converted_yet(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rate(factory, settings, "Road fee", "0.10", currency="EUR")
    [(_, status, reason, expected, params)] = analyse(
        factory, settings, tmp_path, domestic("3000000000012", ("Road fee||3000000000012", 0.41))
    )
    assert (status, reason, expected, params["currency"]) == (
        "MISSING_TARIFF",
        "foreign_currency",
        None,
        "EUR",
    )


def test_r001_line_without_dates_is_missing_data(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rate(factory, settings, "Road fee", "0.41")
    rows = domestic("3000000000013", ("Road fee||3000000000013", 0.41))
    rows[0]["Sending_Date"] = None
    rows[0]["Service_Date"] = None
    [(_, status, reason, _, _)] = analyse(factory, settings, tmp_path, rows)
    assert (status, reason) == ("MISSING_DATA", "no_date")


def test_r015_pickup_requests_get_no_surcharge_verdict(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [
        header(
            "P7600000009",
            "Domestic services",
            0,
            12,
            weight=1,
            parcels=0,
            destination=None,
            remarks1="ZLEC_00009",
        ),
        detail("P7600000009", "Road fee||P7600000009", 12.00),
    ]
    assert analyse(factory, settings, tmp_path, rows) == []


def test_r009_verdict_points_at_its_line_shipment_and_rate(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rate_id = rate(factory, settings, "Road fee", "0.41")
    path = write_workbook(
        tmp_path / "invoice.xlsx", domestic("3000000000014", ("Road fee||3000000000014", 0.41))
    )
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        result = session.scalars(
            select(AuditResult)
            .where(AuditResult.analysis_run_id == run_id)
            .where(AuditResult.rule == "surcharge")
        ).one()
        line = session.get_one(ChargeLine, result.charge_line_id)
        shipment = session.get_one(Shipment, result.shipment_id)
        assert (line.charge_type, line.shipment_id) == ("Road fee", shipment.id)
        assert result.surcharge_rate_id == rate_id


# --- the reference itself ---------------------------------------------------------------------


def test_r073_rate_is_stored_with_its_period_and_source_and_journaled(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    rate_id = rate(factory, settings, "Fuel fee 20-31,5 kg", "2.35")
    with factory() as session:
        stored = session.get_one(SurchargeRate, rate_id)
        assert (
            stored.carrier,
            stored.service_kind,
            stored.charge_type,
            stored.valid_from,
            stored.valid_to,
            stored.basis,
            stored.amount,
            stored.currency,
            stored.source,
        ) == (
            "dpd",
            "domestic",
            "Fuel fee 20-31,5 kg",
            AUGUST,
            AUGUST_END,
            "line_amount",
            Decimal("2.35"),
            "PLN",
            "test reference, fictional",
        )
        entries = session.scalars(select(AuditLog).where(AuditLog.action.like("surcharge.%"))).all()
        assert [(entry.action, entry.outcome, entry.details) for entry in entries] == [
            (
                "surcharge.rate_added",
                "success",
                {"charge": "Fuel fee 20-31,5 kg", "day": "2026-08-01"},
            )
        ]


def test_r073_adjacent_periods_and_another_kind_may_coexist(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    rate(factory, settings, "Road fee", "0.41", end=date(2026, 8, 15))
    rate(factory, settings, "Road fee", "0.42", start=date(2026, 8, 16))
    rate(factory, settings, "Road fee", "0.43", kind="international")
    with factory() as session:
        assert len(session.scalars(select(SurchargeRate)).all()) == 3


@pytest.mark.parametrize(
    ("start", "end"),
    [
        (date(2026, 8, 31), date(2026, 9, 30)),
        (date(2026, 7, 1), date(2026, 8, 1)),
        (date(2026, 8, 10), date(2026, 8, 12)),
        (date(2026, 7, 1), date(2026, 9, 30)),
    ],
    ids=["starts on the last day", "ends on the first day", "inside", "around"],
)
def test_r073_overlapping_period_is_refused(
    factory: sessionmaker[Session], settings: Settings, start: date, end: date
) -> None:
    """Two rates on one day would make the verdict depend on which one is found first."""
    rate(factory, settings, "Road fee", "0.41")
    with pytest.raises(AppError) as caught:
        rate(factory, settings, "Road fee", "0.42", start=start, end=end)
    assert caught.value.code is ErrorCode.SURCHARGE_OVERLAP
    with factory() as session:
        assert len(session.scalars(select(SurchargeRate)).all()) == 1
        rejected = session.scalars(select(AuditLog).where(AuditLog.outcome == "failure")).all()
        assert [(entry.action, entry.details) for entry in rejected] == [
            ("surcharge.rate_added", {"error_code": "E2039"})
        ]


@pytest.mark.parametrize(
    ("changes", "field"),
    [
        ({"charge_type": "Security charge"}, "charge_type"),
        ({"charge_type": "Fuel fee"}, "charge_type"),
        ({"service_kind": "unknown"}, "service_kind"),
        ({"valid_from": date(2026, 9, 1)}, "valid_to"),
        ({"amount": Decimal("-0.01")}, "amount"),
        ({"amount": Decimal("0.415")}, "amount"),
        ({"currency": "USD"}, "currency"),
        ({"source": "  "}, "source"),
    ],
    ids=[
        "not a surcharge",
        "not an invoice name",
        "unknown kind",
        "ends before it starts",
        "negative",
        "three decimals",
        "currency",
        "no source",
    ],
)
def test_r073_invalid_rate_is_refused_with_the_field(
    factory: sessionmaker[Session], settings: Settings, changes: dict[str, Any], field: str
) -> None:
    values: dict[str, Any] = {
        "service_kind": "domestic",
        "charge_type": "Road fee",
        "valid_from": AUGUST,
        "valid_to": AUGUST_END,
        "amount": Decimal("0.41"),
        "currency": "PLN",
        "source": "test reference, fictional",
    } | changes
    with pytest.raises(AppError) as caught:
        add_surcharge_rate(factory, settings, **values)
    assert caught.value.code is ErrorCode.SURCHARGE_INVALID
    assert caught.value.params["field"] == field
    with factory() as session:
        assert session.scalars(select(SurchargeRate)).all() == []


@pytest.mark.parametrize("reason", list(SurchargeReason))
def test_r045_every_surcharge_reason_has_a_text(reason: SurchargeReason) -> None:
    key = f"result.surcharge.{reason.value}"
    for language in ("ru", "en"):
        assert translate(key, language) != key
