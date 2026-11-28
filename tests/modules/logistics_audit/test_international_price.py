"""International base price from the discount card, converted at the NBP rate (R077, R074i, R009).

The synthetic card is ``international_tariff_rules`` in tests/builders.py: France (0; 1] kg 5.00
EUR, (1; 10] kg 6.25 EUR, above 10 kg 9.00 EUR; Spain (0; 1] 5.50, above 1 kg 7.00. Rates are
invented and far from any real one. Every expected amount is worked out here by hand:

- 5.00 EUR at 2.0000 is 10.00 PLN;
- 6.25 EUR at 2.0008 is 12.505 PLN: 12.51 rounded half up, 12.50 rounded down;
- 9.00 EUR at 2.0000 is 18.00 PLN.

The version is chosen by the service date (R068), the rate by the sending date (D31).
"""

from collections.abc import Iterator
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.models import AuditResult, ExchangeRate, Shipment
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.services.rates import load_rates
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff
from app.modules.logistics_audit.services.tolerances import set_tolerance
from tests.modules.logistics_audit.builders import (
    header,
    international_tariff_rules,
    nbp_answer,
    nbp_rate,
    write_tariff_csv_v2,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

# Thursday 20 to Monday 24 August 2026; no table on the weekend.
THURSDAY = nbp_rate("2026-08-20", "2.0000", "160/A/NBP/2026")
FRIDAY = nbp_rate("2026-08-21", "2.0008", "161/A/NBP/2026")
MONDAY = nbp_rate("2026-08-24", "2.0100", "162/A/NBP/2026")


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
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, **version: str
) -> None:
    path = write_tariff_csv_v2(tmp_path / "card.csv", international_tariff_rules(), **version)
    activate_tariff(factory, settings, load_tariff(factory, settings, path).version_id)


def rates(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, *days: dict[str, Any]
) -> None:
    path = tmp_path / "nbp.json"
    path.write_bytes(nbp_answer(list(days)))
    load_rates(factory, settings, path)


def sent(
    consignment: str,
    weight: float,
    price: float,
    *,
    country: str = "FR",
    day: int = 20,
    service_day: int | None = None,
) -> dict[str, Any]:
    row = header(consignment, "Forwarding services", price, price, weight=weight, day=day)
    row["Delivery_City/Country_ID"] = country
    if service_day is not None:
        row["Service_Date"] = datetime(2026, 8, service_day)
    return row


def analyse(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, *rows: dict[str, Any]
) -> dict[str, AuditResult]:
    path = write_workbook(tmp_path / "invoice.xlsx", list(rows))
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        found = session.execute(
            select(AuditResult, Shipment.consignment_no)
            .join(Shipment, AuditResult.shipment_id == Shipment.id)
            .where(AuditResult.analysis_run_id == run_id)
            .where(AuditResult.rule == "base_price")
        ).all()
        return {consignment: result for result, consignment in found}


def verdict(result: AuditResult) -> tuple[str, str, Decimal | None]:
    return result.status, result.reason, result.expected


def test_r077_price_is_the_card_price_of_the_country_and_band_at_the_sending_day_rate(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    found = analyse(factory, settings, tmp_path, sent("4000000000001", 0.8, 10.00))
    result = found["4000000000001"]
    assert verdict(result) == ("OK", "ok_converted", Decimal("10.00"))
    params = result.params
    assert (params["price"], params["currency"], params["country"], params["band"]) == (
        "5.00",
        "EUR",
        "FR",
        "0–1",
    )
    assert (params["rate"], params["table"], params["rate_day"], params["sending_day"]) == (
        "2.0000",
        "160/A/NBP/2026",
        "2026-08-20",
        "2026-08-20",
    )
    assert params["rate_match"] == "same_day"


def test_r009_converted_price_points_at_the_rate_it_used(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    result = analyse(factory, settings, tmp_path, sent("4000000000002", 0.8, 10.00))[
        "4000000000002"
    ]
    with factory() as session:
        rate = session.get_one(ExchangeRate, result.exchange_rate_id)
        assert (rate.table_no, rate.mid) == ("160/A/NBP/2026", Decimal("2.0000"))
        assert result.tariff_version_id is not None


def test_r077_weight_over_the_last_band_is_priced_at_it(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """On the real invoice all 49 parcels over 31.5 kg are billed at the last band (D33)."""
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    result = analyse(factory, settings, tmp_path, sent("4000000000003", 44.52, 18.00))[
        "4000000000003"
    ]
    assert verdict(result) == ("OK", "ok_converted", Decimal("18.00"))
    assert result.params["band"] == "10+"


@pytest.mark.parametrize(
    ("rounding", "expected"), [("half_up", Decimal("12.51")), ("down", Decimal("12.50"))]
)
def test_r079_converted_amount_is_rounded_once_by_the_version_policy(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    rounding: str,
    expected: Decimal,
) -> None:
    card(factory, settings, tmp_path, rounding=rounding)
    rates(factory, settings, tmp_path, FRIDAY)
    set_tolerance(factory, settings, None, Decimal(0), Decimal(0))
    result = analyse(
        factory, settings, tmp_path, sent("4000000000004", 5, float(expected), day=21)
    )["4000000000004"]
    assert verdict(result) == ("OK", "ok_converted", expected)


def test_r102_converted_price_beyond_the_tolerance_is_an_overcharge(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    result = analyse(factory, settings, tmp_path, sent("4000000000005", 0.8, 11.00))[
        "4000000000005"
    ]
    assert verdict(result) == ("OVERCHARGE", "overcharge_converted", Decimal("10.00"))
    assert (result.params["difference"], result.params["percent"]) == ("1.00", "10.0")


def test_r074i_rate_follows_the_sending_day_while_the_version_follows_the_service_day(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Sent Thursday at 2.0000, serviced Friday at 2.0008: 5.00 EUR is 10.00, not 10.004."""
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY, FRIDAY)
    result = analyse(
        factory, settings, tmp_path, sent("4000000000006", 0.8, 10.00, day=20, service_day=21)
    )["4000000000006"]
    assert result.params["table"] == "160/A/NBP/2026"


def test_r074i_saturday_takes_the_friday_table_and_says_so(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """6.25 EUR at Friday's 2.0008 is 12.51; Monday's rate would give 12.56."""
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, FRIDAY, MONDAY)
    result = analyse(factory, settings, tmp_path, sent("4000000000007", 5, 12.51, day=22))[
        "4000000000007"
    ]
    assert verdict(result) == ("OK", "ok_converted", Decimal("12.51"))
    assert (result.params["rate_day"], result.params["sending_day"]) == (
        "2026-08-21",
        "2026-08-22",
    )
    assert result.params["rate_match"] == "earlier_table"


def test_r074i_no_rate_for_the_sending_day_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    result = analyse(factory, settings, tmp_path, sent("4000000000008", 0.8, 10.00))[
        "4000000000008"
    ]
    assert verdict(result) == ("MISSING_TARIFF", "no_rate", None)
    assert (result.params["currency"], result.params["day"]) == ("EUR", "2026-08-20")
    assert result.exchange_rate_id is None


def test_r077_country_missing_from_the_card_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    result = analyse(factory, settings, tmp_path, sent("4000000000009", 0.8, 10.00, country="DE"))[
        "4000000000009"
    ]
    assert verdict(result) == ("MISSING_TARIFF", "no_country", None)
    assert (result.params["country"], result.params["version"]) == ("DE", "TEST-INT-A")


def test_r077_each_country_has_its_own_bands(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Spain above 1 kg: 7.00 EUR at 2.0000 is 14.00 PLN."""
    card(factory, settings, tmp_path)
    rates(factory, settings, tmp_path, THURSDAY)
    result = analyse(factory, settings, tmp_path, sent("4000000000010", 12, 14.00, country="ES"))[
        "4000000000010"
    ]
    assert verdict(result) == ("OK", "ok_converted", Decimal("14.00"))
