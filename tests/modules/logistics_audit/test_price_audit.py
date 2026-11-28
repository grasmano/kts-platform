"""Base-price audit against the price list in force (R066, R068, R079, R080, R102; R009, R085).

The synthetic price list is ``standard_tariff_rules`` in tests/builders.py. Expected prices are
worked out by hand from it: (0; 2] kg 10.00, (2; 10] kg 12.00, (10; 31.5] kg 26.50 less 33% =
17.755, which is 17.76 rounded half up and 17.75 rounded down. All amounts are fictional (R104).
"""

from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.audit import describe
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import AnalysisRun, AuditResult, MoneyTolerance, Shipment
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from app.modules.logistics_audit.services.tariff_audit import PriceReason
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff
from app.modules.logistics_audit.services.tolerances import set_tolerance
from tests.modules.logistics_audit.builders import (
    band,
    flat,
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
    rules: list[dict[str, str]] | None = None,
    *,
    activate: bool = True,
    **version: str,
) -> int:
    label = version.setdefault("label", "TEST-DOMESTIC-A")
    path = write_tariff_csv(tmp_path / f"{label}.csv", rules or standard_tariff_rules(), **version)
    version_id = load_tariff(factory, settings, path).version_id
    if activate:
        activate_tariff(factory, settings, version_id)
    return version_id


def ship(
    consignment: str,
    weight: float | None,
    price: float,
    *,
    domestic: bool = True,
    parcels: int = 1,
) -> dict[str, Any]:
    """A shipment whose header price is its whole total; invoiced on 20.08.2026."""
    return header(
        consignment,
        "Domestic services" if domestic else "Forwarding services",
        price,
        price,
        weight=weight,
        parcels=parcels,
        destination="WA2" if domestic else "FR",
    )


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


def tune(factory: sessionmaker[Session], settings: Settings, percent: str, absolute: str) -> None:
    """Set the global money tolerance, as the settings screen will (R083)."""
    set_tolerance(factory, settings, None, Decimal(percent), Decimal(absolute))


def verdict(result: AuditResult) -> tuple[str, str, Decimal | None]:
    return result.status, result.reason, result.expected


# --- the price of a weight band --------------------------------------------------------------


@pytest.mark.parametrize(
    ("weight", "price", "expected"),
    [
        (1.5, 10.00, "10.00"),
        (2, 10.00, "10.00"),  # the upper bound belongs to the band: "do 2,0 kg"
        (2.01, 12.00, "12.00"),  # the lower bound does not: "powyżej 2,0"
        (31.5, 17.76, "17.76"),
    ],
)
def test_r066_domestic_price_follows_the_band_of_the_dpd_weight(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    weight: float,
    price: float,
    expected: str,
) -> None:
    price_list(factory, settings, tmp_path)
    results = analyse(factory, settings, tmp_path, ship("2000000000001", weight, price))
    assert verdict(results["2000000000001"]) == ("OK", PriceReason.OK, Decimal(expected))


def test_r079_expected_price_uses_the_version_rounding_not_the_printed_price(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """The list prints 17.75; the invoice charges 17.76, which half-up rounding expects."""
    tune(factory, settings, "0", "0")
    price_list(factory, settings, tmp_path)
    results = analyse(factory, settings, tmp_path, ship("2000000000001", 20, 17.76))
    assert verdict(results["2000000000001"]) == ("OK", PriceReason.OK, Decimal("17.76"))


def test_r079_a_version_rounding_down_expects_the_lower_grosz(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    tune(factory, settings, "0", "0")
    price_list(factory, settings, tmp_path, rounding="down")
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 20, 17.76))["2000000000001"]
    assert verdict(result) == ("OVERCHARGE", PriceReason.OVERCHARGE, Decimal("17.75"))
    assert result.difference == Decimal("0.01")


# --- tolerance -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("percent", "absolute", "weight", "price", "status"),
    [
        # 0.40 on 12.00 is 3.3%: below both thresholds.
        ("10", "0.50", 5, 12.40, "OK"),
        # 0.60 is above 0.50 although 5% is below 10%.
        ("10", "0.50", 5, 12.60, "OVERCHARGE"),
        # 0.40 is below 0.50 but 3.3% is above 2%.
        ("2", "0.50", 5, 12.40, "OVERCHARGE"),
        # 0.54 on 17.76 is 3.0%: the absolute threshold alone flags it.
        ("10", "0.50", 20, 18.30, "OVERCHARGE"),
        # Charged 1.00 less than the list.
        ("10", "0.50", 5, 11.00, "UNDERCHARGE"),
    ],
)
def test_r102_price_differs_when_either_threshold_is_exceeded(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    percent: str,
    absolute: str,
    weight: float,
    price: float,
    status: str,
) -> None:
    tune(factory, settings, percent, absolute)
    price_list(factory, settings, tmp_path)
    result = analyse(factory, settings, tmp_path, ship("2000000000001", weight, price))
    assert result["2000000000001"].status == status


def test_r082_override_for_the_charge_decides_its_price(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """0.40 on 12.00 (3.3%) passes the global 10% / 0.50 but not an override of 1% / 0.10."""
    set_tolerance(factory, settings, "Domestic services", Decimal(1), Decimal("0.10"))
    price_list(factory, settings, tmp_path)
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 12.40))
    assert result["2000000000001"].status == "OVERCHARGE"
    params = result["2000000000001"].params
    assert (
        params["tolerance_percent"],
        params["tolerance_absolute"],
        params["tolerance_charge"],
    ) == (
        "1",
        "0.10",
        "Domestic services",
    )


def test_r007_result_names_the_global_tolerance_it_used(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path)
    params = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 12.00))[
        "2000000000001"
    ].params
    assert (
        params["tolerance_percent"],
        params["tolerance_absolute"],
        params["tolerance_charge"],
    ) == (
        "10",
        "0.50",
        None,
    )


def test_r001_analysis_without_a_global_tolerance_stops_with_a_reason(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    with factory() as session:
        session.execute(delete(MoneyTolerance))
        session.commit()
    path = write_workbook(tmp_path / "invoice.xlsx", [ship("2000000000001", 5, 12.00)])
    import_dpd_invoice(factory, settings, path, path.name)
    with pytest.raises(AppError) as caught:
        run_analysis(factory, settings)
    assert (caught.value.code, caught.value.params) == (
        ErrorCode.TOLERANCE_MISSING,
        {"carrier": "dpd"},
    )
    with factory() as session:
        assert session.scalars(select(AnalysisRun)).all() == []


def test_r007_overcharge_shows_what_was_invoiced_expected_and_why(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    version_id = price_list(factory, settings, tmp_path)
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 12.60))["2000000000001"]
    assert (result.status, result.expected, result.actual, result.difference) == (
        "OVERCHARGE",
        Decimal("12.00"),
        Decimal("12.60"),
        Decimal("0.60"),
    )
    assert result.tariff_version_id == version_id
    assert translate(f"result.base_price.{result.reason}", "ru", **result.params) == (
        "Выставлено 12.60 PLN, а по прайсу «TEST-DOMESTIC-A» за вес DPD 5.00 кг (диапазон 2–10 кг) "
        "— 12.00 PLN. Переплата 0.60 PLN (5.0%)."
    )


def test_r002_amount_above_a_million_is_stored_exactly(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """A result column holds money as well as weights: 2 000 000.00 must not break the run."""
    price_list(factory, settings, tmp_path, [band("0", "700", "2000000.00", "0", "2000000.00")])
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 2000000.01))
    assert (result["2000000000001"].status, result["2000000000001"].difference) == (
        "OK",
        Decimal("0.01"),
    )
    assert result["2000000000001"].actual == Decimal("2000000.01")


# --- no verdict without a price --------------------------------------------------------------


def test_r080_weight_outside_every_band_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path)
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 40, 38.00))
    assert verdict(result["2000000000001"]) == (
        "MISSING_TARIFF",
        PriceReason.OUT_OF_BANDS,
        None,
    )


@pytest.mark.parametrize(
    ("loaded", "activate", "valid_from"),
    [
        (False, False, "2026-03-11"),  # nothing loaded
        (True, False, "2026-03-11"),  # a draft is not in force (R071)
        (True, True, "2026-09-01"),  # in force only after the service date (R068)
    ],
    ids=["none", "draft", "later"],
)
def test_r080_no_version_in_force_is_missing_tariff(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    loaded: bool,
    activate: bool,
    valid_from: str,
) -> None:
    if loaded:
        price_list(factory, settings, tmp_path, activate=activate, valid_from=valid_from)
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 12.00))
    assert verdict(result["2000000000001"]) == ("MISSING_TARIFF", PriceReason.NO_VERSION, None)
    assert result["2000000000001"].params == {"service_kind": "domestic", "day": "2026-08-20"}


def test_r080_domestic_list_does_not_price_an_international_shipment(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path)
    result = analyse(factory, settings, tmp_path, ship("1000000000001", 5, 12.00, domestic=False))
    assert verdict(result["1000000000001"]) == ("MISSING_TARIFF", PriceReason.NO_VERSION, None)


def test_r080_version_without_the_charge_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(
        factory,
        settings,
        tmp_path,
        [flat("Weighing and weight verification fee", "7.00", "0", "7.00")],
    )
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 12.00))
    assert verdict(result["2000000000001"]) == ("MISSING_TARIFF", PriceReason.NO_RULE, None)


def test_r074i_price_in_euro_without_a_rate_for_the_sending_day_is_missing_tariff(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """No NBP rate is loaded here; the conversion itself is tested in
    test_international_price.py."""
    price_list(
        factory, settings, tmp_path, [band("0", "31.5", "8.00", "50", "4.00", currency="EUR")]
    )
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 17.00))
    found = result["2000000000001"]
    assert verdict(found) == ("MISSING_TARIFF", PriceReason.NO_RATE, None)
    assert (found.params["currency"], found.params["day"]) == ("EUR", "2026-08-20")


def test_r062_multi_parcel_price_is_unverifiable(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path)
    result = analyse(factory, settings, tmp_path, ship("2000000000001", 20, 24.00, parcels=2))
    assert verdict(result["2000000000001"]) == ("UNVERIFIABLE", PriceReason.MULTI_PARCEL, None)


def test_r001_missing_weight_or_dates_are_missing_data(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path)
    undated = ship("2000000000002", 5, 12.00) | {"Service_Date": None, "Sending_Date": None}
    results = analyse(factory, settings, tmp_path, ship("2000000000001", None, 12.00), undated)
    assert verdict(results["2000000000001"]) == (
        "MISSING_DATA",
        PriceReason.NO_INVOICE_WEIGHT,
        None,
    )
    assert verdict(results["2000000000002"]) == ("MISSING_DATA", PriceReason.NO_DATE, None)


def test_r015_pickup_requests_get_no_price_verdict(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    price_list(factory, settings, tmp_path)
    pickup = header(
        "P7600000001", "Domestic services", 12, 12, weight=1, parcels=0, destination=None
    )
    results = analyse(factory, settings, tmp_path, ship("2000000000001", 5, 12.00), pickup)
    assert set(results) == {"2000000000001"}


# --- one saved analysis ----------------------------------------------------------------------


def test_r085_one_analysis_holds_every_rule_and_the_versions_it_used(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    version_id = price_list(factory, settings, tmp_path)
    # A second domestic version in force later: loaded, active, but not used on 20.08.2026.
    price_list(factory, settings, tmp_path, label="TEST-DOMESTIC-B", valid_from="2026-09-01")
    path = write_workbook(
        tmp_path / "invoice.xlsx",
        [ship("2000000000001", 5, 12.00), ship("1000000000001", 5, 30.00, domestic=False)],
    )
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        run = session.get_one(AnalysisRun, run_id)
        assert [item.id for item in run.tariff_versions] == [version_id]
        rules = {
            (consignment, rule)
            for rule, consignment in session.execute(
                select(AuditResult.rule, Shipment.consignment_no)
                .join(Shipment, AuditResult.shipment_id == Shipment.id)
                .where(AuditResult.analysis_run_id == run_id)
            )
        }
        journal = [describe(entry, "ru") for entry in session.scalars(select(AuditLog))]
    # Domestic has no technical limit, so no verdict on it unless charged (R063).
    assert rules == {
        ("2000000000001", "weight"),
        ("2000000000001", "base_price"),
        ("1000000000001", "weight"),
        ("1000000000001", "technical_limit"),
        ("1000000000001", "base_price"),
    }
    # No order file was loaded: both weights lack data, and the international price has no list.
    assert journal[-1] == "Выполнен анализ: отправлений 2, с пометками 2"


@pytest.mark.parametrize("reason", list(PriceReason))
def test_r045_every_price_reason_has_a_text(reason: PriceReason) -> None:
    assert translate(f"result.base_price.{reason}", "ru") != f"result.base_price.{reason}"
