"""Price-list versions from the CSV exchange format (R067-R071, R068, R069i).

Every expected value is worked out by hand in ``tests/builders.py`` or in the test itself; none
is computed by the code under test.
"""

import hashlib
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit import tariff_cli
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.models import TariffRule, TariffVersion
from app.modules.logistics_audit.services import tariffs
from app.modules.logistics_audit.services.tariffs import (
    activate_tariff,
    load_tariff,
    tariff_in_force,
)
from tests.modules.logistics_audit.builders import (
    TARIFF_HEADER,
    band,
    country_band,
    flat,
    international_tariff_rules,
    standard_tariff_rules,
    write_tariff_csv,
    write_tariff_csv_v2,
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


def rejected(
    factory: sessionmaker[Session], settings: Settings, path: Path, code: ErrorCode
) -> AppError:
    with pytest.raises(AppError) as caught:
        load_tariff(factory, settings, path)
    assert caught.value.code is code
    with factory() as session:
        assert session.scalars(select(TariffVersion)).all() == []
    return caught.value


# --- loading ---------------------------------------------------------------------------------


def test_r070_valid_price_list_loads_as_a_draft_with_every_rule(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(tmp_path / "domestic.csv", standard_tariff_rules())
    result = load_tariff(factory, settings, path)
    assert (result.label, result.rules, result.duplicate) == ("TEST-DOMESTIC-A", 4, False)
    with factory() as session:
        version = session.get_one(TariffVersion, result.version_id)
        assert (version.carrier, version.service_kind, version.status) == (
            "dpd",
            "domestic",
            "draft",
        )
        assert (version.valid_from, version.format_version, version.rounding) == (
            date(2026, 3, 11),
            1,
            "half_up",
        )
        rules = [
            (
                rule.charge_type,
                rule.basis,
                rule.scope,
                rule.weight_from,
                rule.weight_to,
                rule.base_price,
                rule.discount_percent,
                rule.list_price,
                rule.currency,
                rule.source_row,
            )
            for rule in version.rules
        ]
    D = Decimal
    assert rules == [
        (
            "Domestic services",
            "weight_band",
            "parcel",
            D(0),
            D(2),
            D("20.00"),
            D(50),
            D("10.00"),
            "PLN",
            2,
        ),
        (
            "Domestic services",
            "weight_band",
            "parcel",
            D(2),
            D(10),
            D("24.00"),
            D(50),
            D("12.00"),
            "PLN",
            3,
        ),
        (
            "Domestic services",
            "weight_band",
            "parcel",
            D(10),
            D("31.5"),
            D("26.50"),
            D(33),
            D("17.75"),
            "PLN",
            4,
        ),
        (
            "Weighing and weight verification fee",
            "flat",
            "parcel",
            None,
            None,
            D("7.00"),
            D(0),
            D("7.00"),
            "PLN",
            5,
        ),
    ]


def test_r069i_version_keeps_its_provenance_and_the_file_hash(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(tmp_path / "domestic.csv", standard_tariff_rules())
    result = load_tariff(factory, settings, path)
    with factory() as session:
        version = session.get_one(TariffVersion, result.version_id)
        assert (
            version.source_name,
            version.source_sha256,
            version.prepared_by,
            version.prepared_on,
            version.csv_sha256,
        ) == (
            "fictional-offer.pdf",
            "ab" * 32,
            "Test Preparer",
            date(2026, 9, 24),
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )


def test_r070_excel_bom_is_accepted(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(tmp_path / "bom.csv", standard_tariff_rules(), encoding="utf-8-sig")
    assert load_tariff(factory, settings, path).rules == 4


def test_r027_same_file_twice_is_a_no_op(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(tmp_path / "domestic.csv", standard_tariff_rules())
    first = load_tariff(factory, settings, path)
    again = load_tariff(factory, settings, path)
    assert (again.version_id, again.duplicate) == (first.version_id, True)
    with factory() as session:
        assert len(session.scalars(select(TariffRule)).all()) == 4


def test_r068_a_loaded_version_is_never_overwritten_under_its_label(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_tariff(factory, settings, write_tariff_csv(tmp_path / "a.csv", standard_tariff_rules()))
    changed = [*standard_tariff_rules()[:3], flat("Road fee", "0.40", "0", "0.40")]
    with pytest.raises(AppError) as caught:
        load_tariff(factory, settings, write_tariff_csv(tmp_path / "b.csv", changed))
    assert caught.value.code is ErrorCode.TARIFF_LABEL_TAKEN
    assert caught.value.params == {"label": "TEST-DOMESTIC-A"}
    with factory() as session:
        charges = {rule.charge_type for rule in session.scalars(select(TariffRule))}
    assert charges == {"Domestic services", "Weighing and weight verification fee"}


# --- arithmetic of the price list ------------------------------------------------------------


@pytest.mark.parametrize("listed", ["17.75", "17.76"])
def test_r070_list_price_may_round_either_way_to_a_grosz(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, listed: str
) -> None:
    """26.50 less 33% is 17.755: a real offer prints such a price rounded down in one table and
    rounded up in another (D28)."""
    path = write_tariff_csv(tmp_path / "t.csv", [band("0", "20", "26.50", "33", listed)])
    assert load_tariff(factory, settings, path).rules == 1


@pytest.mark.parametrize(
    ("base", "discount", "listed", "exact"),
    [
        # 26.50 * 0.67 = 17.755: 17.74 is a grosz beyond either rounding.
        ("26.50", "33", "17.74", "17.755"),
        # 20.00 * 0.60 = 12.00 exactly: nothing to round.
        ("20.00", "40", "12.01", "12.00"),
        # The base price typed as the list price: 30.00 less 60% is 12.00.
        ("30.00", "60", "30.00", "12.00"),
    ],
)
def test_r070_list_price_must_follow_from_base_and_discount(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    base: str,
    discount: str,
    listed: str,
    exact: str,
) -> None:
    rules = [band("0", "2", "20.00", "50", "10.00"), band("2", "20", base, discount, listed)]
    error = rejected(
        factory,
        settings,
        write_tariff_csv(tmp_path / "t.csv", rules),
        ErrorCode.TARIFF_PRICE_MISMATCH,
    )
    assert error.params == {
        "row": 3,
        "base": base,
        "discount": discount,
        "listed": listed,
        "exact": exact,
    }


# --- weight bands ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("second_from", "expected", "found"),
    [("3", "2", "3"), ("1.5", "2", "1.5")],
    ids=["gap", "overlap"],
)
def test_r070_bands_follow_each_other_without_gap_or_overlap(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    second_from: str,
    expected: str,
    found: str,
) -> None:
    rules = [
        band("0", "2", "20.00", "50", "10.00"),
        band(second_from, "10", "24.00", "50", "12.00"),
    ]
    error = rejected(
        factory,
        settings,
        write_tariff_csv(tmp_path / "t.csv", rules),
        ErrorCode.TARIFF_BANDS_BROKEN,
    )
    assert error.params == {
        "charge": "Domestic services",
        "row": 3,
        "expected": expected,
        "found": found,
    }


def test_r070_bands_start_at_zero(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [band("0.5", "2", "20.00", "50", "10.00")]
    error = rejected(
        factory,
        settings,
        write_tariff_csv(tmp_path / "t.csv", rules),
        ErrorCode.TARIFF_BANDS_BROKEN,
    )
    assert error.params == {
        "charge": "Domestic services",
        "row": 2,
        "expected": "0",
        "found": "0.5",
    }


def test_r070_bands_may_come_in_any_order_in_the_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = list(reversed(standard_tariff_rules()))
    assert load_tariff(factory, settings, write_tariff_csv(tmp_path / "t.csv", rules)).rules == 4


def test_r070_bands_of_different_charges_are_checked_separately(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [
        *standard_tariff_rules(),
        band("0", "31.5", "30.00", "90", "3.00", charge="Exceeding the technical limitations"),
    ]
    assert load_tariff(factory, settings, write_tariff_csv(tmp_path / "t.csv", rules)).rules == 5


def test_r070_one_charge_has_one_basis_scope_and_currency(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [
        band("0", "2", "20.00", "50", "10.00"),
        band("2", "10", "24.00", "50", "12.00", scope="shipment"),
    ]
    error = rejected(
        factory,
        settings,
        write_tariff_csv(tmp_path / "t.csv", rules),
        ErrorCode.TARIFF_CHARGE_INCONSISTENT,
    )
    assert error.params == {"charge": "Domestic services", "row": 3}


def test_r070_a_fixed_fee_is_one_row(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [flat("Road fee", "0.40", "0", "0.40"), flat("Road fee", "0.50", "0", "0.50")]
    error = rejected(
        factory,
        settings,
        write_tariff_csv(tmp_path / "t.csv", rules),
        ErrorCode.TARIFF_CHARGE_INCONSISTENT,
    )
    assert error.params == {"charge": "Road fee", "row": 3}


def test_r013_charge_name_must_be_an_invoice_name(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """ "31.5" with a dot is not the invoice's "31,5"."""
    rules = [flat("Fuel fee 20-31.5 kg", "1.00", "0", "1.00")]
    error = rejected(
        factory,
        settings,
        write_tariff_csv(tmp_path / "t.csv", rules),
        ErrorCode.TARIFF_CHARGE_UNKNOWN,
    )
    assert error.params == {"charge": "Fuel fee 20-31.5 kg", "row": 2}


# --- file shape and values -------------------------------------------------------------------


def test_r070_header_must_match_the_format(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    header = [name for name in TARIFF_HEADER if name != "rounding"] + ["comment"]
    path = write_tariff_csv(tmp_path / "t.csv", standard_tariff_rules(), header=header)
    error = rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)
    # "comment", the last of 19 columns, by its letter.
    assert error.params == {"missing": "rounding", "unexpected": "S"}


def test_r070_semicolon_file_from_excel_is_refused_on_its_header(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(tmp_path / "t.csv", standard_tariff_rules(), delimiter=";")
    rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)


def test_r070_non_utf8_file_is_refused(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(
        tmp_path / "t.csv", standard_tariff_rules(), encoding="cp1250", prepared_by="Łucja Żółć"
    )
    rejected(factory, settings, path, ErrorCode.TARIFF_UNREADABLE)


def test_r070_header_without_rows_is_refused(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rejected(factory, settings, write_tariff_csv(tmp_path / "t.csv", []), ErrorCode.TARIFF_EMPTY)


def test_r070_unknown_format_version_is_refused(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(tmp_path / "t.csv", standard_tariff_rules(), format_version="3")
    error = rejected(factory, settings, path, ErrorCode.TARIFF_FORMAT_UNSUPPORTED)
    assert error.params == {"found": "3", "supported": "1, 2"}


def test_r070_format_2_needs_its_country_column(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv(tmp_path / "t.csv", standard_tariff_rules(), format_version="2")
    error = rejected(factory, settings, path, ErrorCode.SCHEMA_MISMATCH)
    assert error.params == {"missing": "country", "unexpected": "-"}


def test_r070_version_fields_are_the_same_in_every_row(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = standard_tariff_rules()
    rules[2] = rules[2] | {"valid_from": "2026-04-01"}
    error = rejected(
        factory,
        settings,
        write_tariff_csv(tmp_path / "t.csv", rules),
        ErrorCode.TARIFF_VERSION_MIXED,
    )
    assert error.params == {"column": "valid_from", "row": 4}


@pytest.mark.parametrize(
    ("column", "value"),
    [
        ("carrier", "gls"),
        ("service_kind", "unknown"),
        ("label", ""),
        ("valid_from", "11.03.2026"),
        ("rounding", "nearest"),
        ("source_name", ""),
        ("source_sha256", "xyz"),
        ("prepared_by", ""),
        ("prepared_on", "2026-02-30"),
        ("basis", "table"),
        ("scope", "order"),
        ("base_price", "abc"),
        ("base_price", "-20.00"),
        ("base_price", "20.005"),
        ("base_price", "2e1"),
        ("base_price", "NaN"),
        ("base_price", "20,00"),
        ("discount_percent", "100"),
        ("discount_percent", "-1"),
        ("list_price", ""),
        ("currency", "USD"),
        ("weight_to_kg", "0"),
        ("weight_to_kg", ""),
    ],
)
def test_r070_invalid_value_names_its_column_and_row(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    column: str,
    value: str,
) -> None:
    rules = [band("0", "2", "20.00", "50", "10.00") | {column: value}]
    error = rejected(
        factory, settings, write_tariff_csv(tmp_path / "t.csv", rules), ErrorCode.VALUE_INVALID
    )
    assert error.params == {"column": column, "row": 2}


def test_r070_fixed_fee_has_no_weight(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [flat("Road fee", "0.40", "0", "0.40") | {"weight_to_kg": "31.5"}]
    error = rejected(
        factory, settings, write_tariff_csv(tmp_path / "t.csv", rules), ErrorCode.VALUE_INVALID
    )
    assert error.params == {"column": "weight_to_kg", "row": 2}


def test_r031_oversized_file_is_refused(tmp_path: Path) -> None:
    small = Settings(data_dir=tmp_path / "var", max_upload_bytes=100)
    small.ensure_directories()
    upgrade_database(small)
    engine = create_db_engine(small)
    try:
        path = write_tariff_csv(tmp_path / "t.csv", standard_tariff_rules())
        with pytest.raises(AppError) as caught:
            load_tariff(create_session_factory(engine), small, path)
        assert caught.value.code is ErrorCode.FILE_TOO_LARGE
    finally:
        engine.dispose()


# --- putting a version into force and choosing it by date ------------------------------------


def load(
    factory: sessionmaker[Session], settings: Settings, path: Path, label: str, valid_from: str
) -> int:
    csv = write_tariff_csv(path, standard_tariff_rules(), label=label, valid_from=valid_from)
    return load_tariff(factory, settings, csv).version_id


def in_force(factory: sessionmaker[Session], day: date) -> str | None:
    with factory() as session:
        version = tariff_in_force(session, "dpd", "domestic", day)
        return None if version is None else version.label


def test_r071_a_draft_is_not_in_force_until_a_person_activates_it(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    version_id = load(factory, settings, tmp_path / "a.csv", "A", "2026-03-11")
    assert in_force(factory, date(2026, 8, 20)) is None
    activated = activate_tariff(factory, settings, version_id)
    assert (activated.label, activated.status) == ("A", "active")
    assert in_force(factory, date(2026, 8, 20)) == "A"


def test_r068_version_is_chosen_by_date_not_as_the_latest(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    later = load(factory, settings, tmp_path / "b.csv", "B", "2026-09-01")
    earlier = load(factory, settings, tmp_path / "a.csv", "A", "2026-03-11")
    activate_tariff(factory, settings, later)
    activate_tariff(factory, settings, earlier)
    assert in_force(factory, date(2026, 3, 10)) is None
    assert in_force(factory, date(2026, 3, 11)) == "A"
    assert in_force(factory, date(2026, 8, 31)) == "A"
    assert in_force(factory, date(2026, 9, 1)) == "B"
    with factory() as session:
        assert tariff_in_force(session, "dpd", "international", date(2026, 9, 1)) is None


def test_r068_two_versions_in_force_cannot_share_a_start_date(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    first = load(factory, settings, tmp_path / "a.csv", "A", "2026-03-11")
    second = load(factory, settings, tmp_path / "b.csv", "B", "2026-03-11")
    activate_tariff(factory, settings, first)
    with pytest.raises(AppError) as caught:
        activate_tariff(factory, settings, second)
    assert caught.value.code is ErrorCode.TARIFF_START_TAKEN
    assert caught.value.params == {"label": "A", "day": "2026-03-11"}
    with factory() as session:
        assert session.get_one(TariffVersion, second).status == "draft"


def test_r068_two_activations_at_once_leave_one_version_in_force(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The activation's own look-up misses a rival put into force at the same moment; the
    database index refuses the second all the same, with the usual message (review WP3)."""
    first = load(factory, settings, tmp_path / "a.csv", "A", "2026-03-11")
    second = load(factory, settings, tmp_path / "b.csv", "B", "2026-03-11")
    activate_tariff(factory, settings, first)
    original = tariffs._in_force_from
    misses = [True]  # the first look-up runs before the rival's commit is visible

    def racing(*args: Any) -> TariffVersion | None:
        if misses:
            misses.pop()
            return None
        return original(*args)

    monkeypatch.setattr(tariffs, "_in_force_from", racing)
    with pytest.raises(AppError) as caught:
        activate_tariff(factory, settings, second)
    assert caught.value.code is ErrorCode.TARIFF_START_TAKEN
    assert caught.value.params == {"label": "A", "day": "2026-03-11"}
    with factory() as session:
        assert session.get_one(TariffVersion, second).status == "draft"


def test_r071_only_a_draft_can_be_activated(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    version_id = load(factory, settings, tmp_path / "a.csv", "A", "2026-03-11")
    activate_tariff(factory, settings, version_id)
    with pytest.raises(AppError) as caught:
        activate_tariff(factory, settings, version_id)
    assert caught.value.code is ErrorCode.TARIFF_NOT_DRAFT
    assert caught.value.params == {"version": version_id}


def test_activating_a_missing_version_is_not_found(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    with pytest.raises(AppError) as caught:
        activate_tariff(factory, settings, 999)
    assert caught.value.code is ErrorCode.NOT_FOUND


# --- journal ---------------------------------------------------------------------------------


def test_r042_loading_activating_and_refusing_are_journaled(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    version_id = load(factory, settings, tmp_path / "a.csv", "A", "2026-03-11")
    activate_tariff(factory, settings, version_id)
    with pytest.raises(AppError):
        load_tariff(factory, settings, write_tariff_csv(tmp_path / "bad.csv", []))
    with factory() as session:
        entries = [
            (entry.action, entry.outcome, entry.object_id, entry.details)
            for entry in session.scalars(select(AuditLog).order_by(AuditLog.id))
        ]
    assert entries == [
        ("tariff.loaded", "success", str(version_id), {"rules": 4}),
        ("tariff.activated", "success", str(version_id), {"rules": 4}),
        ("tariff.loaded", "failure", None, {"error_code": "E2029"}),
    ]


# --- command line ----------------------------------------------------------------------------


def test_cli_loads_lists_and_activates_a_price_list(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_tariff_csv(tmp_path / "domestic.csv", standard_tariff_rules())

    def run(*argv: str) -> int:
        return tariff_cli.main(list(argv), settings=settings, configure_logs=False)

    assert run("list") == 0
    assert run("load", str(path)) == 0
    assert run("load", str(path)) == 0
    assert run("activate", "1") == 0
    assert run("list") == 0
    assert capsys.readouterr().out.splitlines() == [
        "Версий прайсов пока нет.",
        "Прайс загружен как черновик: версия 1 «TEST-DOMESTIC-A», правил 4. Проверьте его и "
        "переведите в действующие командой activate 1.",
        "Этот файл уже загружен: версия 1 «TEST-DOMESTIC-A».",
        "Версия 1 «TEST-DOMESTIC-A» действует с 2026-03-11.",
        "1: «TEST-DOMESTIC-A», внутренний, с 2026-03-11, действует, правил 4",
    ]


def test_cli_explains_a_refused_file_and_fails(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_tariff_csv(tmp_path / "empty.csv", [])
    assert tariff_cli.main(["load", str(path)], settings=settings, configure_logs=False) == 1
    assert capsys.readouterr().out.strip() == (
        "В файле прайса нет ни одной строки с ценой. Добавьте строки под заголовком и загрузите "
        "файл снова."
    )


# --- format 2: prices by destination country (R077) ------------------------------------------


def test_r077_format_2_keeps_country_open_last_band_and_absent_base(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = write_tariff_csv_v2(tmp_path / "int.csv", international_tariff_rules())
    result = load_tariff(factory, settings, path)
    assert (result.label, result.rules) == ("TEST-INT-A", 6)
    with factory() as session:
        version = session.get_one(TariffVersion, result.version_id)
        assert (version.format_version, version.service_kind) == (2, "international")
        rules = [
            (
                rule.charge_type,
                rule.country,
                rule.weight_from,
                rule.weight_to,
                rule.base_price,
                rule.discount_percent,
                rule.list_price,
                rule.currency,
            )
            for rule in version.rules
        ]
    assert rules == [
        (
            "Forwarding services",
            "FR",
            Decimal(0),
            Decimal(1),
            None,
            Decimal(40),
            Decimal("5.00"),
            "EUR",
        ),
        (
            "Forwarding services",
            "FR",
            Decimal(1),
            Decimal(10),
            None,
            Decimal(40),
            Decimal("6.25"),
            "EUR",
        ),
        ("Forwarding services", "FR", Decimal(10), None, None, Decimal(40), Decimal("9.00"), "EUR"),
        (
            "Forwarding services",
            "ES",
            Decimal(0),
            Decimal(1),
            None,
            Decimal(40),
            Decimal("5.50"),
            "EUR",
        ),
        ("Forwarding services", "ES", Decimal(1), None, None, Decimal(40), Decimal("7.00"), "EUR"),
        (
            "Exceeding the technical limitations",
            None,
            None,
            None,
            None,
            Decimal(80),
            Decimal("3.00"),
            "EUR",
        ),
    ]


def test_r070_format_2_still_checks_arithmetic_where_a_base_is_given(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """10.00 less 40 % is 6.00, not 6.25."""
    rules = [country_band("FR", "0", "", "6.25", base="10.00")]
    path = write_tariff_csv_v2(tmp_path / "int.csv", rules)
    rejected(factory, settings, path, ErrorCode.TARIFF_PRICE_MISMATCH)


def test_r067_format_1_still_requires_the_base_price(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = standard_tariff_rules()
    rules[0] = rules[0] | {"base_price": ""}
    error = rejected(
        factory, settings, write_tariff_csv(tmp_path / "t.csv", rules), ErrorCode.VALUE_INVALID
    )
    assert error.params == {"column": "base_price", "row": 2}


def test_r070_format_1_band_needs_its_upper_bound(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = standard_tariff_rules()
    rules[2] = rules[2] | {"weight_to_kg": ""}
    error = rejected(
        factory, settings, write_tariff_csv(tmp_path / "t.csv", rules), ErrorCode.VALUE_INVALID
    )
    assert error.params == {"column": "weight_to_kg", "row": 4}


@pytest.mark.parametrize("country", ["fr", "FRA", "F1", ""])
def test_r077_band_needs_a_two_letter_country_code(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, country: str
) -> None:
    rules = [country_band(country, "0", "", "5.00")]
    error = rejected(
        factory,
        settings,
        write_tariff_csv_v2(tmp_path / "int.csv", rules),
        ErrorCode.VALUE_INVALID,
    )
    assert error.params == {"column": "country", "row": 2}


def test_r077_fixed_fee_applies_to_every_country(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [
        country_band("FR", "0", "", "5.00"),
        flat("Security charge", "", "10", "1.00", currency="EUR") | {"country": "FR"},
    ]
    error = rejected(
        factory,
        settings,
        write_tariff_csv_v2(tmp_path / "int.csv", rules),
        ErrorCode.VALUE_INVALID,
    )
    assert error.params == {"column": "country", "row": 3}


def test_r070_bands_are_continuous_per_country(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [
        country_band("FR", "0", "1", "5.00"),
        country_band("FR", "2", "", "6.00"),
        country_band("ES", "0", "", "5.50"),
    ]
    error = rejected(
        factory,
        settings,
        write_tariff_csv_v2(tmp_path / "int.csv", rules),
        ErrorCode.TARIFF_BANDS_BROKEN,
    )
    assert error.params["row"] == 3


def test_r070_only_the_last_band_may_stay_open(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    rules = [country_band("FR", "0", "", "5.00"), country_band("FR", "1", "", "6.00")]
    error = rejected(
        factory,
        settings,
        write_tariff_csv_v2(tmp_path / "int.csv", rules),
        ErrorCode.VALUE_INVALID,
    )
    assert error.params == {"column": "weight_to_kg", "row": 2}
