"""The price of the technical-limit and security lines from the price list in force (R077, R074i,
R009, R102).

The card prices both per parcel in EUR. A technical-limit line carries its parcel's number, so it
holds one parcel; the security line is one line per shipment, so it holds every parcel. On the
real two-parcel shipment the security amount is the doubled EUR price converted and rounded once,
not a rounded amount doubled (analysis of 24.09.2026).

Fictional values, worked out by hand (rates far from any real one):
- technical limit 3.00 EUR at 2.0000 is 6.00 PLN;
- security 1.15 EUR at 2.0000 is 2.30 PLN; two parcels at 2.0022: 2.30 * 2.0022 = 4.60506, so
  4.61 PLN, where 2 * round(1.15 * 2.0022) would give 4.60.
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
from app.modules.logistics_audit.models import AuditResult, ChargeLine, ExchangeRate
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.services.line_price import LineReason
from app.modules.logistics_audit.services.rates import load_rates
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff
from tests.modules.logistics_audit.builders import (
    detail,
    flat,
    header,
    international_tariff_rules,
    nbp_answer,
    nbp_rate,
    standard_tariff_rules,
    write_tariff_csv,
    write_tariff_csv_v2,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

THURSDAY = nbp_rate("2026-08-20", "2.0000", "160/A/NBP/2026")
FRIDAY = nbp_rate("2026-08-21", "2.0022", "161/A/NBP/2026")
SECURITY = flat("Security charge", "", "10", "1.15", currency="EUR") | {"country": ""}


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


def card(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    rules: list[dict[str, str]] | None = None,
) -> None:
    rows = rules if rules is not None else [*international_tariff_rules(), SECURITY]
    path = write_tariff_csv_v2(tmp_path / "card.csv", rows)
    activate_tariff(factory, settings, load_tariff(factory, settings, path).version_id)


def rates(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, *days: dict[str, Any]
) -> None:
    path = tmp_path / "nbp.json"
    path.write_bytes(nbp_answer(list(days)))
    load_rates(factory, settings, path)


def shipment(
    consignment: str,
    lines: list[tuple[str, float]],
    *,
    parcels: int = 1,
    weight: float = 44.52,
    day: int = 20,
) -> list[dict[str, Any]]:
    """An international shipment to France whose header price is 18.00, as the card prices it."""
    total = round(18.00 + sum(amount for _, amount in lines), 2)
    rows = [
        header(
            consignment,
            "Forwarding services",
            18.00,
            total,
            weight=weight,
            parcels=parcels,
            day=day,
        )
    ]
    rows += [detail(consignment, service, amount) for service, amount in lines]
    return rows


def analyse(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, rows: list[dict[str, Any]]
) -> list[tuple[str, AuditResult]]:
    path = write_workbook(tmp_path / "invoice.xlsx", rows)
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        return [
            (line, result)
            for result, line in session.execute(
                select(AuditResult, ChargeLine.raw_description)
                .join(ChargeLine, AuditResult.charge_line_id == ChargeLine.id)
                .where(AuditResult.analysis_run_id == run_id)
                .where(AuditResult.rule == "line_price")
                .order_by(ChargeLine.source_row)
            ).all()
        ]


def verdicts(found: list[tuple[str, AuditResult]]) -> list[tuple[str, str, str, Decimal | None]]:
    return [(line, result.status, result.reason, result.expected) for line, result in found]


def test_r077_technical_limit_and_security_lines_are_priced_from_the_card(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    rows = shipment(
        "5000000000001",
        [
            ("Exceeding the technical limitations||5000000000001", 6.00),
            ("Security charge", 2.30),
            ("Road fee||5000000000001", 0.41),
        ],
    )
    found = analyse(factory, settings, tmp_path, rows)
    assert verdicts(found) == [
        (
            "Exceeding the technical limitations||5000000000001",
            "OK",
            "ok_converted",
            Decimal("6.00"),
        ),
        ("Security charge", "OK", "ok_converted", Decimal("2.30")),
    ]
    params = found[1][1].params
    assert (params["price"], params["currency"], params["count"]) == ("1.15", "EUR", 1)
    assert (params["rate"], params["table"], params["rate_match"]) == (
        "2.0000",
        "160/A/NBP/2026",
        "same_day",
    )


def test_r009_line_verdict_points_at_its_line_version_and_rate(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    [(_, result)] = analyse(
        factory, settings, tmp_path, shipment("5000000000002", [("Security charge", 2.30)])
    )
    with factory() as session:
        line = session.get_one(ChargeLine, result.charge_line_id)
        rate = session.get_one(ExchangeRate, result.exchange_rate_id)
        assert (line.charge_type, rate.table_no) == ("Security charge", "160/A/NBP/2026")
        assert result.tariff_version_id is not None
        assert result.shipment_id == line.shipment_id


def test_r077_security_line_of_two_parcels_is_the_doubled_price_rounded_once(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, FRIDAY)
    rows = shipment(
        "5000000000003",
        [
            ("Security charge", 4.61),
            ("Exceeding the technical limitations||5000000000004", 6.01),
        ],
        parcels=2,
        day=21,
    )
    found = analyse(factory, settings, tmp_path, rows)
    assert verdicts(found) == [
        ("Security charge", "OK", "ok_converted", Decimal("4.61")),
        # A parcel's own line holds one parcel: 3.00 * 2.0022 = 6.0066, so 6.01.
        (
            "Exceeding the technical limitations||5000000000004",
            "OK",
            "ok_converted",
            Decimal("6.01"),
        ),
    ]
    assert found[0][1].params["count"] == 2


def test_r102_line_beyond_the_tolerance_is_flagged(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """6.80 against 6.00: 0.80 is beyond 0.50 PLN."""
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    rows = shipment("5000000000005", [("Exceeding the technical limitations||5000000000005", 6.80)])
    [(_, result)] = analyse(factory, settings, tmp_path, rows)
    assert (result.status, result.reason, result.expected) == (
        "OVERCHARGE",
        "overcharge_converted",
        Decimal("6.00"),
    )
    assert (result.params["difference"], result.params["percent"]) == ("0.80", "13.3")


def test_r074i_no_rate_for_the_sending_day_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    [(_, result)] = analyse(
        factory, settings, tmp_path, shipment("5000000000006", [("Security charge", 2.30)])
    )
    assert (result.status, result.reason, result.expected) == ("MISSING_TARIFF", "no_rate", None)
    assert (result.params["currency"], result.params["day"]) == ("EUR", "2026-08-20")


def test_r080_no_version_in_force_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    [(_, result)] = analyse(
        factory, settings, tmp_path, shipment("5000000000007", [("Security charge", 2.30)])
    )
    assert (result.status, result.reason) == ("MISSING_TARIFF", "no_version")
    assert (result.params["service_kind"], result.params["day"]) == ("international", "2026-08-20")


def test_r080_version_without_the_charge_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path, international_tariff_rules())
    rates(factory, settings, tmp_path, THURSDAY)
    [(_, result)] = analyse(
        factory, settings, tmp_path, shipment("5000000000008", [("Security charge", 2.30)])
    )
    assert (result.status, result.reason) == ("MISSING_TARIFF", "no_rule")
    assert (result.params["charge"], result.params["version"]) == ("Security charge", "TEST-INT-A")


# --- fixed fees in PLN (slice 3E) -------------------------------------------------------------

# The synthetic domestic list: weighing 7.00 PLN per parcel (standard_tariff_rules), plus a fee
# per shipment: 5.00 less 20 % is 4.00.
PHONE = flat("Wrong/no phone number to recipient", "5.00", "20", "4.00", scope="shipment")


def domestic_list(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> None:
    path = write_tariff_csv(tmp_path / "domestic.csv", [*standard_tariff_rules(), PHONE])
    activate_tariff(factory, settings, load_tariff(factory, settings, path).version_id)


def domestic(
    consignment: str, lines: list[tuple[str, float]], *, parcels: int = 1
) -> list[dict[str, Any]]:
    """A domestic shipment of 12.5 kg: header price 17.76 by the synthetic bands."""
    total = round(17.76 + sum(amount for _, amount in lines), 2)
    rows = [
        header(
            consignment,
            "Domestic services",
            17.76,
            total,
            weight=12.5,
            parcels=parcels,
            destination="WA2",
        )
    ]
    rows += [detail(consignment, service, amount) for service, amount in lines]
    return rows


def test_r076_fixed_fees_in_pln_are_priced_from_the_domestic_list(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    domestic_list(factory, settings, tmp_path)
    rows = domestic(
        "6000000000001",
        [
            ("Weighing and weight verification fee||6000000000001", 7.00),
            ("Wrong/no phone number to recipient", 4.00),
        ],
    )
    found = analyse(factory, settings, tmp_path, rows)
    assert verdicts(found) == [
        ("Weighing and weight verification fee||6000000000001", "OK", "ok", Decimal("7.00")),
        ("Wrong/no phone number to recipient", "OK", "ok", Decimal("4.00")),
    ]
    params = found[1][1].params
    assert (params["price"], params["currency"], params["count"]) == ("4.00", "PLN", 1)
    assert found[1][1].exchange_rate_id is None


def test_r076_per_parcel_fee_on_a_shipment_line_holds_every_parcel(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Weighing 7.00 per parcel on a line without a parcel number, two parcels: 14.00."""
    domestic_list(factory, settings, tmp_path)
    rows = domestic("6000000000002", [("Weighing and weight verification fee", 14.00)], parcels=2)
    [(_, result)] = analyse(factory, settings, tmp_path, rows)
    assert (result.status, result.expected, result.params["count"]) == (
        "OK",
        Decimal("14.00"),
        2,
    )


def test_r102_fixed_fee_beyond_the_tolerance_is_an_overcharge(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """4.60 against 4.00: 0.60 is beyond 0.50 PLN."""
    domestic_list(factory, settings, tmp_path)
    rows = domestic("6000000000003", [("Wrong/no phone number to recipient", 4.60)])
    [(_, result)] = analyse(factory, settings, tmp_path, rows)
    assert (result.status, result.reason, result.expected) == (
        "OVERCHARGE",
        "overcharge",
        Decimal("4.00"),
    )


def test_r075i_zone_fee_waits_for_the_zone_table(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """The fee depends on the recipient's postal code in a DPD table the project does not have."""
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    [(_, result)] = analyse(
        factory, settings, tmp_path, shipment("6000000000004", [("Zone fee", 9.99)])
    )
    assert (result.status, result.reason, result.expected) == (
        "MISSING_TARIFF",
        "no_zone_table",
        None,
    )
    assert result.params == {"charge": "Zone fee"}


def test_r015_pickup_requests_get_no_line_verdict(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    domestic_list(factory, settings, tmp_path)
    rows = [
        header(
            "P7600000001",
            "Domestic services",
            0,
            4.00,
            weight=1,
            parcels=0,
            destination=None,
            remarks1="ZLEC_00001",
        ),
        detail("P7600000001", "Wrong/no phone number to recipient", 4.00),
    ]
    assert analyse(factory, settings, tmp_path, rows) == []


@pytest.mark.parametrize("reason", list(LineReason))
def test_r045_every_line_reason_has_a_text(reason: LineReason) -> None:
    key = f"result.line_price.{reason.value}"
    assert translate(key, "ru") != key
    assert translate(key, "en") != key
