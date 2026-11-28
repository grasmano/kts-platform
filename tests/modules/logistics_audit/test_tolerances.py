"""Money tolerances in the database: global plus overrides per charge type (R081-R083, R044)."""

from collections.abc import Iterator
from decimal import Decimal

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.audit import describe
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.models import MoneyTolerance
from app.modules.logistics_audit.services.tolerances import (
    Tolerance,
    load_tolerances,
    remove_tolerance,
    set_tolerance,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

DOMESTIC = "Domestic services"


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


def current(factory: sessionmaker[Session], charge: str) -> Tolerance:
    with factory() as session:
        return load_tolerances(session, "dpd").for_charge(charge)


def test_r081_global_tolerance_starts_at_ten_percent_or_fifty_groszy(
    factory: sessionmaker[Session],
) -> None:
    """The defaults proposed to the customer on 22.09.2026 (CUSTOMER_MEETING, 6.4)."""
    with factory() as session:
        tolerances = load_tolerances(session, "dpd")
    assert tolerances.default == Tolerance(Decimal(10), Decimal("0.50"), None)
    assert tolerances.overrides == {}


# The two tests of migration 0011 (the environment's tolerance moved into the database) are
# not ported: the platform's baseline migration seeds the old defaults, and no installation of
# the platform ever had the setting in its environment.


def test_r082_override_applies_only_to_its_charge(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    set_tolerance(factory, settings, DOMESTIC, Decimal(1), Decimal("0.10"))
    assert current(factory, DOMESTIC) == Tolerance(Decimal(1), Decimal("0.10"), DOMESTIC)
    assert current(factory, "Road fee") == Tolerance(Decimal(10), Decimal("0.50"), None)


def test_r083_global_and_override_change_in_place(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    set_tolerance(factory, settings, None, Decimal(5), Decimal("1.00"))
    set_tolerance(factory, settings, DOMESTIC, Decimal(1), Decimal("0.10"))
    set_tolerance(factory, settings, DOMESTIC, Decimal(2), Decimal("0.20"))
    assert current(factory, "Road fee") == Tolerance(Decimal(5), Decimal("1.00"), None)
    assert current(factory, DOMESTIC) == Tolerance(Decimal(2), Decimal("0.20"), DOMESTIC)
    with factory() as session:
        assert len(session.scalars(select(MoneyTolerance)).all()) == 2


def test_r082_removed_override_falls_back_to_global(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    set_tolerance(factory, settings, DOMESTIC, Decimal(1), Decimal("0.10"))
    remove_tolerance(factory, settings, DOMESTIC)
    assert current(factory, DOMESTIC) == Tolerance(Decimal(10), Decimal("0.50"), None)
    with pytest.raises(AppError) as caught:
        remove_tolerance(factory, settings, DOMESTIC)
    assert caught.value.code is ErrorCode.NOT_FOUND


@pytest.mark.parametrize(
    ("percent", "absolute", "field"),
    [
        ("-1", "0.50", "percent"),
        ("100.5", "0.50", "percent"),
        ("10", "-0.01", "absolute"),
        ("10", "0.005", "absolute"),
    ],
)
def test_r046_invalid_threshold_is_refused_and_nothing_changes(
    factory: sessionmaker[Session], settings: Settings, percent: str, absolute: str, field: str
) -> None:
    with pytest.raises(AppError) as caught:
        set_tolerance(factory, settings, DOMESTIC, Decimal(percent), Decimal(absolute))
    assert (caught.value.code, caught.value.params) == (
        ErrorCode.TOLERANCE_INVALID,
        {"field": field},
    )
    assert current(factory, DOMESTIC) == Tolerance(Decimal(10), Decimal("0.50"), None)


def test_r013_override_names_an_invoice_charge(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    with pytest.raises(AppError) as caught:
        set_tolerance(factory, settings, "Fuel fee 20-31.5 kg", Decimal(1), Decimal("0.10"))
    assert (caught.value.code, caught.value.params) == (
        ErrorCode.TOLERANCE_CHARGE_UNKNOWN,
        {"charge": "Fuel fee 20-31.5 kg"},
    )


def test_r044_every_change_is_journaled(factory: sessionmaker[Session], settings: Settings) -> None:
    set_tolerance(factory, settings, None, Decimal(5), Decimal("1"))
    set_tolerance(factory, settings, DOMESTIC, Decimal("1.5"), Decimal("0.10"))
    remove_tolerance(factory, settings, DOMESTIC)
    with factory() as session:
        journal = [describe(entry, "ru") for entry in session.scalars(select(AuditLog))]
    assert journal == [
        "Общий порог расхождения сумм: 5% или 1.00 PLN",
        "Порог для «Domestic services»: 1.5% или 0.10 PLN",
        "Порог для «Domestic services» снят, действует общий",
    ]
