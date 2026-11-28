"""The disputed amount: what the weight DPD invoiced costs over the company's weight (R006, R087).

Only shipments with a weight discrepancy have one. The base price is priced from the list twice,
at DPD's weight and at the company's; a technical-limit charge is disputed in full when the
company's weight is within the limit. Fuel is not counted — its rates are unknown (question 6) —
but a different fuel band at the company's weight is shown. The amount is DPD's minus the
company's: below zero, DPD charged less than the company's weight would cost.

Fictional values, worked out by hand. Master: TS-SMALL 20 x 25 x 50 cm, 4 kg gross — 5 kg at
5000, 4.17 at 6000; TS-BIG 50 x 50 x 60, 28 kg — 30 kg at 5000; TS-ALPHA50 60 x 40 x 30, 14 kg —
14.4 kg at 5000. Card for France: (1; 10] 6.25 EUR, above 10 kg 9.00 EUR, technical limit 3.00
EUR; rate 2.0000. Domestic list: (2; 10] 12.00, (10; 31.5] 17.76 PLN.
"""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import AuditResult, Shipment
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.disputed import DisputedReason
from app.modules.logistics_audit.services.imports import import_company_orders, import_dpd_invoice
from app.modules.logistics_audit.services.rates import load_rates
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff
from tests.modules.logistics_audit.builders import (
    detail,
    header,
    international_tariff_rules,
    nbp_answer,
    nbp_rate,
    order,
    product,
    standard_tariff_rules,
    write_order_book,
    write_tariff_csv,
    write_tariff_csv_v2,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

LIMIT = "Exceeding the technical limitations"
MASTER = [
    product("TS-SMALL", 20, 25, 50, 4),
    product("TS-BIG", 50, 50, 60, 28),
    product("TS-ALPHA50", 60, 40, 30, 14),
]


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


@pytest.fixture
def prices(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> None:
    for path in (
        write_tariff_csv(tmp_path / "domestic.csv", standard_tariff_rules()),
        write_tariff_csv_v2(tmp_path / "card.csv", international_tariff_rules()),
    ):
        activate_tariff(factory, settings, load_tariff(factory, settings, path).version_id)
    books = write_order_book(tmp_path / "orders.xlsx", [order("REF-1", "TS-SMALL")], MASTER)
    import_company_orders(factory, settings, books, "All orders 19.08.2026.xlsx")


def rates(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> None:
    path = tmp_path / "nbp.json"
    path.write_bytes(nbp_answer([nbp_rate("2026-08-20", "2.0000", "160/A/NBP/2026")]))
    load_rates(factory, settings, path)


def ship(
    consignment: str,
    article: str,
    weight: float,
    *,
    domestic: bool = False,
    lines: list[tuple[str, float]] | None = None,
) -> list[dict[str, Any]]:
    extra = lines or []
    rows = [
        header(
            consignment,
            "Domestic services" if domestic else "Forwarding services",
            20.00,
            round(20.00 + sum(amount for _, amount in extra), 2),
            weight=weight,
            destination="WA2" if domestic else "FR",
            remarks1=f";{article};x;;;;",
        )
    ]
    rows += [detail(consignment, service, amount) for service, amount in extra]
    return rows


def disputed(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, *shipments: list[Any]
) -> dict[str, AuditResult]:
    path = write_workbook(tmp_path / "invoice.xlsx", [row for item in shipments for row in item])
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        return {
            consignment: result
            for result, consignment in session.execute(
                select(AuditResult, Shipment.consignment_no)
                .join(Shipment, AuditResult.shipment_id == Shipment.id)
                .where(AuditResult.analysis_run_id == run_id)
                .where(AuditResult.rule == "disputed")
            ).all()
        }


def amounts(result: AuditResult) -> tuple[str, str, Decimal | None, Decimal | None, Decimal | None]:
    return result.status, result.reason, result.actual, result.expected, result.difference


@pytest.mark.usefixtures("prices")
def test_r006_heavier_invoiced_weight_in_a_dearer_band_is_disputed(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """12 kg invoiced, 5 kg expected: 9.00 EUR against 6.25 EUR, 18.00 against 12.50 PLN."""
    rates(factory, settings, tmp_path)
    found = disputed(factory, settings, tmp_path, ship("9000000000001", "TS-SMALL", 12))
    result = found["9000000000001"]
    assert amounts(result) == (
        "WEIGHT_DISCREPANCY",
        "disputed",
        Decimal("18.00"),
        Decimal("12.50"),
        Decimal("5.50"),
    )
    params = result.params
    assert (params["dpd_weight"], params["company_weight"]) == ("12.00", "5.00")
    assert (params["band_dpd"], params["band_company"]) == ("10+", "1–10")
    assert (params["base_dpd"], params["base_company"], params["limit"]) == (
        "18.00",
        "12.50",
        "0.00",
    )


@pytest.mark.usefixtures("prices")
def test_r006_technical_limit_charge_within_the_company_weight_is_disputed_in_full(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """44.52 kg invoiced, 30 kg expected: the same band above 10 kg, but the technical-limit
    charge of 6.00 PLN would not be due at 30 kg. Fuel moves from over 31.5 to 20-31.5."""
    rates(factory, settings, tmp_path)
    rows = ship(
        "9000000000002",
        "TS-BIG",
        44.52,
        lines=[(f"{LIMIT}||9000000000002", 6.00), ("Fuel fee over 31,5 kg||9000000000002", 1.00)],
    )
    result = disputed(factory, settings, tmp_path, rows)["9000000000002"]
    assert amounts(result) == (
        "WEIGHT_DISCREPANCY",
        "disputed",
        Decimal("24.00"),
        Decimal("18.00"),
        Decimal("6.00"),
    )
    assert (result.params["limit"], result.params["base_dpd"], result.params["base_company"]) == (
        "6.00",
        "18.00",
        "18.00",
    )
    assert (result.params["fuel_dpd"], result.params["fuel_company"]) == (
        "Fuel fee over 31,5 kg",
        "Fuel fee 20-31,5 kg",
    )


@pytest.mark.usefixtures("prices")
def test_r006_lighter_invoiced_weight_gives_a_negative_amount(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """9 kg invoiced, 14.4 kg expected: 12.50 PLN against 18.00, DPD charged 5.50 less."""
    rates(factory, settings, tmp_path)
    result = disputed(factory, settings, tmp_path, ship("9000000000003", "TS-ALPHA50", 9))[
        "9000000000003"
    ]
    assert amounts(result) == (
        "WEIGHT_DISCREPANCY",
        "disputed",
        Decimal("12.50"),
        Decimal("18.00"),
        Decimal("-5.50"),
    )


@pytest.mark.usefixtures("prices")
def test_r006_discrepancy_in_the_same_band_costs_nothing(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """8 kg invoiced, 5 kg expected: both in (1; 10]."""
    rates(factory, settings, tmp_path)
    result = disputed(factory, settings, tmp_path, ship("9000000000004", "TS-SMALL", 8))[
        "9000000000004"
    ]
    assert amounts(result) == (
        "WEIGHT_DISCREPANCY",
        "same_band",
        Decimal("12.50"),
        Decimal("12.50"),
        Decimal("0.00"),
    )


@pytest.mark.usefixtures("prices")
def test_r006_domestic_amount_is_in_pln_without_a_rate(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """12 kg invoiced; TS-SMALL at 6000 is 4.17 kg, not above the 10 kg floor, so the gross
    4 kg counts: 17.76 against 12.00."""
    result = disputed(
        factory, settings, tmp_path, ship("9000000000005", "TS-SMALL", 12, domestic=True)
    )["9000000000005"]
    assert amounts(result) == (
        "WEIGHT_DISCREPANCY",
        "disputed",
        Decimal("17.76"),
        Decimal("12.00"),
        Decimal("5.76"),
    )


@pytest.mark.usefixtures("prices")
def test_r080_amount_without_a_rate_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    result = disputed(factory, settings, tmp_path, ship("9000000000006", "TS-SMALL", 12))[
        "9000000000006"
    ]
    assert (result.status, result.reason, result.difference) == (
        "MISSING_TARIFF",
        "no_rate",
        None,
    )


@pytest.mark.usefixtures("prices")
def test_r006_shipment_whose_weight_agrees_has_no_disputed_amount(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rates(factory, settings, tmp_path)
    assert disputed(factory, settings, tmp_path, ship("9000000000007", "TS-SMALL", 5)) == {}


@pytest.mark.parametrize("reason", list(DisputedReason))
def test_r045_every_disputed_reason_has_a_text(reason: DisputedReason) -> None:
    key = f"result.disputed.{reason.value}"
    assert translate(key, "ru") != key
    assert translate(key, "en") != key
