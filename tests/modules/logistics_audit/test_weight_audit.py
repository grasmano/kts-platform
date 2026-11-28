"""Weight audit and the technical-limit check (R005, R006, R058-R064i, R100).

Expected weights are worked out by hand in each test from the synthetic rows: volume in cm3
divided by the divisor, then the heavier of that and the gross weight.
"""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.audit import describe
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.models import AnalysisRun, AuditResult, Shipment, WeightProfile
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_company_orders, import_dpd_invoice
from app.modules.logistics_audit.services.weight_audit import LimitReason, WeightReason
from tests.modules.logistics_audit.builders import (
    detail,
    header,
    order,
    product,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

LIMIT = "Exceeding the technical limitations"

MASTER = [
    # 60 * 40 * 30 = 72000 cm3: 14.4 kg at 5000, 12 kg at 6000; gross 14.
    product("TS-ALPHA50", 60, 40, 30, 14),
    # 50 * 50 * 60 = 150000 cm3: 30 kg at 5000; gross 28.
    product("TS-BIG", 50, 50, 60, 28),
    # 20 * 25 * 50 = 25000 cm3: 5 kg at 5000; gross 4.
    product("TS-SMALL", 20, 25, 50, 4),
    # 56 * 8.5 * 20: the width typed wrong, flagged at import.
    product("TS-TYPO", 56, 8.5, 20, 20.6),
    # 60 * 50 * 30 = 90000 cm3: 15 kg at 6000, above the domestic 10 kg floor; gross 8.
    product("TS-LIGHT", 60, 50, 30, 8),
    # 50 * 40 * 30 = 60000 cm3: exactly 10 kg at 6000, not above the floor; gross 6.
    product("TS-EDGE", 50, 40, 30, 6),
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
def master(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> None:
    path = write_order_book(tmp_path / "orders.xlsx", [order("REF-900", "TS-ALPHA50")], MASTER)
    import_company_orders(factory, settings, path, "All orders 19.08.2026.xlsx")


def ship(
    consignment: str,
    article: str | None,
    weight: float | None,
    *,
    domestic: bool = False,
    parcels: int = 1,
    limit_charge: bool = False,
    ref: str = "",
    day: int = 20,
) -> list[dict[str, Any]]:
    """A shipment with an optional technical-limit charge; totals add up."""
    service = "Domestic services" if domestic else "Forwarding services"
    extra = 18.20 if limit_charge else 0
    rows = [
        header(
            consignment,
            service,
            20.00,
            round(20.00 + extra, 2),
            weight=weight,
            parcels=parcels,
            destination="WA2" if domestic else "FR",
            remarks1=f"{ref};{article or ''};x;;;;",
            day=day,
        )
    ]
    if limit_charge:
        rows.append(detail(consignment, f"{LIMIT}||{consignment}", 18.20))
    return rows


def audit(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, *shipments: list[Any]
) -> dict[tuple[str, str], AuditResult]:
    rows = [row for item in shipments for row in item]
    path = write_workbook(tmp_path / "invoice.xlsx", rows)
    import_dpd_invoice(factory, settings, path, path.name)
    run_id = run_analysis(factory, settings)
    with factory() as session:
        found = session.execute(
            select(AuditResult, Shipment.consignment_no)
            .join(Shipment, AuditResult.shipment_id == Shipment.id)
            .where(AuditResult.analysis_run_id == run_id)
        ).all()
        return {(consignment, result.rule): result for result, consignment in found}


def verdict(result: AuditResult) -> tuple[str, str]:
    return result.status, result.reason


# --- expected weight (R058, R059) ------------------------------------------------------------


@pytest.mark.usefixtures("master")
def test_r058_r059_divisor_follows_the_kind_of_delivery(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    results = audit(
        factory,
        settings,
        tmp_path,
        ship("1000000000001", "TS-ALPHA50", 14.5),  # abroad: max(14, 72000 / 5000 = 14.4)
        ship("1000000000002", "TS-ALPHA50", 14.5, domestic=True),  # max(14, 72000 / 6000 = 12)
    )
    abroad = results[("1000000000001", "weight")]
    home = results[("1000000000002", "weight")]
    assert (abroad.expected, abroad.params["divisor"]) == (Decimal("14.4"), 5000)
    assert (home.expected, home.params["divisor"]) == (Decimal("14"), 6000)
    assert verdict(abroad) == ("OK", WeightReason.OK)


@pytest.mark.usefixtures("master")
def test_r059_the_order_s_own_measures_come_first(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_order_book(
        tmp_path / "day.xlsx", [order("REF-100", "TS-ALPHA50", weight=16)], MASTER
    )
    import_company_orders(factory, settings, path, "All orders 20.08.2026.xlsx")
    results = audit(factory, settings, tmp_path, ship("1000000000001", None, 16, ref="REF-100"))
    # The order says 16 kg gross; 60 * 40 * 30 / 5000 = 14.4.
    weight = results[("1000000000001", "weight")]
    assert (weight.expected, weight.order_row_id is not None) == (Decimal("16"), True)


# --- the discrepancy thresholds (R100) --------------------------------------------------------


@pytest.mark.usefixtures("master")
@pytest.mark.parametrize(
    ("article", "invoiced", "status"),
    [
        ("TS-BIG", 32.9, "OK"),  # 30 expected: +2.9 kg is more than 1 kg but only 9.7%
        ("TS-BIG", 33.01, "WEIGHT_DISCREPANCY"),  # +3.01 kg, 10.03%
        ("TS-BIG", 26, "WEIGHT_DISCREPANCY"),  # -4 kg, -13.3%: both directions count
        ("TS-SMALL", 5.9, "OK"),  # 5 expected: +18% but only 0.9 kg
        ("TS-SMALL", 6.01, "WEIGHT_DISCREPANCY"),  # +1.01 kg, 20.2%
    ],
)
def test_r100_discrepancy_needs_both_thresholds(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    article: str,
    invoiced: float,
    status: str,
) -> None:
    results = audit(factory, settings, tmp_path, ship("1000000000001", article, invoiced))
    assert results[("1000000000001", "weight")].status == status


@pytest.mark.usefixtures("master")
def test_r007_discrepancy_explains_itself(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    results = audit(factory, settings, tmp_path, ship("1000000000001", "TS-BIG", 44.52))
    weight = results[("1000000000001", "weight")]
    assert (weight.expected, weight.actual, weight.difference) == (
        Decimal("30"),
        Decimal("44.52"),
        Decimal("14.52"),
    )
    assert translate(f"result.weight.{weight.reason}", "ru", **weight.params) == (
        "Вес DPD 44.52 кг, ожидалось 30.00 кг: брутто 28.00 кг, объёмный 30.00 кг при делителе "
        "5000. Разница +14.52 кг (+48.4%)."
    )


# --- domestic volumetric floor (R103) ----------------------------------------------------------


@pytest.mark.usefixtures("master")
@pytest.mark.parametrize(
    ("article", "weight", "status", "reason", "expected"),
    [
        # 25000 / 6000 = 4.1667 is above gross 4 but not above 10 kg: gross alone is expected.
        ("TS-SMALL", 4, "OK", WeightReason.OK_BELOW_FLOOR, "4"),
        # 5.1 against 4 is 1.1 kg and 27.5%; against 4.1667 it would have been 0.93 kg, OK.
        ("TS-SMALL", 5.1, "WEIGHT_DISCREPANCY", WeightReason.DISCREPANCY_BELOW_FLOOR, "4"),
        # Exactly 10 kg is not above the floor.
        ("TS-EDGE", 6, "OK", WeightReason.OK_BELOW_FLOOR, "6"),
        # 15 kg is above the floor and above gross 8: counted.
        ("TS-LIGHT", 15, "OK", WeightReason.OK, "15"),
    ],
)
def test_r103_domestic_volumetric_counts_only_above_ten_kilograms(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    article: str,
    weight: float,
    status: str,
    reason: WeightReason,
    expected: str,
) -> None:
    results = audit(
        factory, settings, tmp_path, ship("2000000000001", article, weight, domestic=True)
    )
    result = results[("2000000000001", "weight")]
    assert (*verdict(result), result.expected) == (status, reason, Decimal(expected))


@pytest.mark.usefixtures("master")
def test_r103_international_has_no_volumetric_floor(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # 25000 / 5000 = 5 kg over gross 4, counted although below 10 kg.
    results = audit(factory, settings, tmp_path, ship("1000000000001", "TS-SMALL", 5))
    result = results[("1000000000001", "weight")]
    assert (*verdict(result), result.expected) == ("OK", WeightReason.OK, Decimal("5"))


@pytest.mark.usefixtures("master")
def test_r103_floor_is_explained_when_it_decides(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    results = audit(
        factory, settings, tmp_path, ship("2000000000001", "TS-SMALL", 5.1, domestic=True)
    )
    weight = results[("2000000000001", "weight")]
    assert translate(f"result.weight.{weight.reason}", "ru", **weight.params) == (
        "Вес DPD 5.10 кг, ожидалось 4.00 кг — вес брутто: объёмный 4.17 кг при делителе 6000 "
        "не учитывается, он не больше 10.00 кг. Разница +1.10 кг (+27.5%)."
    )


# --- missing evidence (R001, R064i) -----------------------------------------------------------


@pytest.mark.usefixtures("master")
@pytest.mark.parametrize(
    ("shipment", "status", "reason"),
    [
        (ship("1000000000001", None, 14), "MISSING_DATA", WeightReason.NO_ARTICLE),
        (ship("1000000000001", "TS-NONE", 14), "MISSING_DATA", WeightReason.PRODUCT_NOT_FOUND),
        (ship("1000000000001", "TS-TYPO", 20), "UNVERIFIABLE", WeightReason.IMPLAUSIBLE_DIMENSIONS),
        (
            ship("1000000000001", "TS-ALPHA50", 30, parcels=2),
            "UNVERIFIABLE",
            WeightReason.MULTI_PARCEL,
        ),
        (ship("1000000000001", "TS-ALPHA50", None), "MISSING_DATA", WeightReason.NO_INVOICE_WEIGHT),
    ],
)
def test_r001_without_evidence_the_status_says_what_is_missing(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    shipment: list[Any],
    status: str,
    reason: WeightReason,
) -> None:
    results = audit(factory, settings, tmp_path, shipment)
    assert verdict(results[("1000000000001", "weight")]) == (status, reason)


def test_r001_no_order_files_no_master(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    results = audit(factory, settings, tmp_path, ship("1000000000001", "TS-ALPHA50", 14))
    assert verdict(results[("1000000000001", "weight")]) == (
        "MISSING_DATA",
        WeightReason.NO_MASTER,
    )


@pytest.mark.usefixtures("master")
def test_r080_unknown_kind_of_delivery_has_no_profile(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rows = [header("1000000000001", "Brand new service", 20, 20, remarks1=";TS-ALPHA50;x;;;;")]
    results = audit(factory, settings, tmp_path, rows)
    assert verdict(results[("1000000000001", "weight")]) == (
        "MISSING_TARIFF",
        WeightReason.NO_PROFILE,
    )


# --- technical limit (R006, R061-R063) --------------------------------------------------------


@pytest.mark.usefixtures("master")
@pytest.mark.parametrize(
    ("invoiced", "charged", "status", "reason"),
    [
        (31.5, False, "OK", LimitReason.NOT_CHARGED),  # 31.5 is not above the limit
        (31.55, True, "OK", LimitReason.CHARGED),
        (31.55, False, "UNDERCHARGE", LimitReason.MISSING_CHARGE),
        (31.5, True, "OVERCHARGE", LimitReason.CHARGED_WITHOUT_BASIS),
    ],
)
def test_r061_charge_agrees_with_the_invoiced_weight(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    invoiced: float,
    charged: bool,
    status: str,
    reason: LimitReason,
) -> None:
    shipment = ship("1000000000001", "TS-BIG", invoiced, limit_charge=charged)
    results = audit(factory, settings, tmp_path, shipment)
    assert verdict(results[("1000000000001", "technical_limit")]) == (status, reason)


@pytest.mark.usefixtures("master")
def test_r062_two_parcels_leave_the_limit_unverifiable(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    results = audit(factory, settings, tmp_path, ship("1000000000001", "TS-BIG", 43.37, parcels=2))
    assert verdict(results[("1000000000001", "technical_limit")]) == (
        "UNVERIFIABLE",
        LimitReason.MULTI_PARCEL,
    )


@pytest.mark.usefixtures("master")
def test_r063_domestic_parcels_have_no_technical_limit(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    results = audit(
        factory,
        settings,
        tmp_path,
        ship("1000000000001", "TS-BIG", 40, domestic=True),
        ship("1000000000002", "TS-BIG", 40, domestic=True, limit_charge=True),
    )
    assert ("1000000000001", "technical_limit") not in results
    assert verdict(results[("1000000000002", "technical_limit")]) == (
        "UNVERIFIABLE",
        LimitReason.CHARGED_WITHOUT_LIMIT,
    )


@pytest.mark.usefixtures("master")
def test_r006_charge_agrees_with_dpd_while_dpd_weight_disagrees_with_ours(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # The acceptance example: DPD 44.52 kg with the charge, ours 30 kg.
    shipment = ship("1000000000001", "TS-BIG", 44.52, limit_charge=True)
    results = audit(factory, settings, tmp_path, shipment)
    limit = results[("1000000000001", "technical_limit")]
    assert verdict(limit) == ("OK", LimitReason.CHARGED)
    assert limit.params["company_weight_over_limit"] is False
    assert results[("1000000000001", "weight")].status == "WEIGHT_DISCREPANCY"


# --- profiles (R008, R058) --------------------------------------------------------------------


@pytest.mark.usefixtures("master")
def test_r008_a_dated_profile_takes_over_from_its_date(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    with factory() as session:
        session.add(
            WeightProfile(
                carrier="dpd",
                service_kind="international",
                volumetric_divisor=4000,
                chargeable_rule="max_gross_volumetric",
                valid_from=date(2026, 8, 15),
                parcel_limit_kg=Decimal("31.5"),
                source="fictional test rule",
            )
        )
        session.commit()
    results = audit(
        factory,
        settings,
        tmp_path,
        ship("1000000000001", "TS-ALPHA50", 18, day=20),  # 72000 / 4000 = 18
        ship("1000000000002", "TS-ALPHA50", 14.4, day=10),  # before 15.08: 72000 / 5000
    )
    assert results[("1000000000001", "weight")].expected == Decimal("18")
    assert results[("1000000000002", "weight")].expected == Decimal("14.4")


def test_r058_second_undated_profile_for_one_kind_is_refused(
    factory: sessionmaker[Session],
) -> None:
    with factory() as session, pytest.raises(IntegrityError):
        session.add(
            WeightProfile(
                carrier="dpd",
                service_kind="international",
                volumetric_divisor=4000,
                chargeable_rule="max_gross_volumetric",
                valid_from=None,
                source="fictional test rule",
            )
        )
        session.commit()


# --- the saved analysis (R009, R015, R085) ----------------------------------------------------


@pytest.mark.usefixtures("master")
def test_r009_analysis_keeps_its_inputs_profiles_and_journal(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    pickup = header("P7600000001", "Domestic services", 0, 12, weight=1, parcels=0,
                    destination=None, remarks1="ZLEC_00001")  # fmt: skip
    fee = detail("P7600000001", "Ineffective collection", 12.00)
    results = audit(
        factory,
        settings,
        tmp_path,
        ship("1000000000001", "TS-BIG", 44.52, limit_charge=True),
        [pickup, fee],
    )
    # Pickup requests are not audited (R015).
    assert {consignment for consignment, _ in results} == {"1000000000001"}
    with factory() as session:
        run = session.scalars(select(AnalysisRun)).one()
        assert sorted(item.source_type for item in run.inputs) == ["company_orders", "dpd_invoice"]
        profile = session.get_one(
            WeightProfile, results[("1000000000001", "weight")].weight_profile_id
        )
        assert (profile.service_kind, profile.volumetric_divisor) == ("international", 5000)
        entries = [describe(entry, "ru") for entry in session.scalars(select(AuditLog))]
    assert entries[-1] == "Выполнен анализ: отправлений 1, с пометками 1"


@pytest.mark.parametrize(
    "key",
    [f"result.weight.{reason.value}" for reason in WeightReason]
    + [f"result.technical_limit.{reason.value}" for reason in LimitReason],
)
def test_r047_every_reason_has_a_text(key: str) -> None:
    assert translate(key, "ru") != key


# --- review 2B: plausibility of the measures actually used -----------------------------------


@pytest.mark.usefixtures("master")
@pytest.mark.parametrize(
    ("size", "status"),
    [
        # The order's own box is plausible although the master's width is a typo:
        # 56 * 56 * 20 / 5000 = 12.544 under the gross 20.6, so 20.6 is expected.
        ((56, 56, 20), "OK"),
        # The order repeats the typo: 20.6 kg in 9.52 dm3 is not a box anyone ships.
        ((56, 8.5, 20), "UNVERIFIABLE"),
    ],
)
def test_r059_plausibility_is_judged_on_the_measures_used(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    size: tuple[float, float, float],
    status: str,
) -> None:
    path = write_order_book(
        tmp_path / "day.xlsx", [order("REF-100", "TS-TYPO", weight=20.6, size=size)], MASTER
    )
    import_company_orders(factory, settings, path, "All orders 20.08.2026.xlsx")
    results = audit(factory, settings, tmp_path, ship("1000000000001", None, 21, ref="REF-100"))
    assert results[("1000000000001", "weight")].status == status


# --- review 2B, P2: the technical-limit result names its evidence (R009) ----------------------


@pytest.mark.usefixtures("master")
def test_r009_limit_result_points_at_the_order_and_product_behind_it(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_order_book(tmp_path / "day.xlsx", [order("REF-100", "TS-BIG", weight=28)], MASTER)
    import_company_orders(factory, settings, path, "All orders 20.08.2026.xlsx")
    results = audit(
        factory,
        settings,
        tmp_path,
        ship("1000000000001", None, 44.52, limit_charge=True, ref="REF-100"),  # via the order
        ship("1000000000002", "TS-BIG", 44.52, limit_charge=True),  # via the master only
    )
    for consignment in ("1000000000001", "1000000000002"):
        weight = results[(consignment, "weight")]
        limit = results[(consignment, "technical_limit")]
        assert limit.params["company_weight_over_limit"] is False
        assert (limit.order_row_id, limit.product_id) == (weight.order_row_id, weight.product_id)
        assert limit.product_id is not None
    assert results[("1000000000001", "technical_limit")].order_row_id is not None
