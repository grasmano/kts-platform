"""StrictNumeric and UTCDateTime binding rules (ARCHITECTURE §5.3)."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy.dialects import postgresql

from app.core.types import (
    Money,
    Quantity,
    StrictNumeric,
    UTCDateTime,
    significant_fraction_digits,
)

DIALECT = postgresql.dialect()  # type: ignore[no-untyped-call]


def bind(column: StrictNumeric, value: object) -> object:
    return column.process_bind_param(value, DIALECT)


def test_decimal_is_stored_unchanged() -> None:
    assert bind(Money(), Decimal("1234.50")) == Decimal("1234.50")


def test_trailing_zeros_beyond_scale_are_accepted() -> None:
    # 1.2300 has four decimal places written, but its value fits two.
    assert bind(Money(), Decimal("1.2300")) == Decimal("1.2300")


@pytest.mark.parametrize("value", [1.5, 1, "1.50", True])
def test_non_decimal_is_refused(value: object) -> None:
    with pytest.raises(TypeError):
        bind(Money(), value)


def test_extra_fractional_digits_are_refused_not_rounded() -> None:
    with pytest.raises(ValueError, match="fractional digits"):
        bind(Money(), Decimal("0.005"))


def test_digits_beyond_context_precision_are_not_hidden() -> None:
    # 31 significant digits: normalize() at the default 28-digit context would show 1.23.
    with pytest.raises(ValueError, match="fractional digits"):
        bind(Money(), Decimal("1.230000000000000000000000000001"))


@pytest.mark.parametrize(
    ("text", "digits"),
    [
        ("1.2300", 2),
        ("100", 0),
        ("1E+2", 0),
        ("0.000", 0),
        ("-0.0100", 2),
        ("5E-3", 3),
        ("1.23" + "0" * 4300, 2),  # beyond int()'s default string-conversion limit
    ],
)
def test_significant_fraction_digits(text: str, digits: int) -> None:
    assert significant_fraction_digits(Decimal(text)) == digits


@pytest.mark.parametrize("value", [Decimal("NaN"), Decimal("Infinity")])
def test_non_finite_is_refused(value: Decimal) -> None:
    with pytest.raises(ValueError, match="non-finite"):
        bind(Money(), value)


def test_precision_limit() -> None:
    column = StrictNumeric(5, 2)
    assert bind(column, Decimal("999.99")) == Decimal("999.99")
    with pytest.raises(ValueError, match="exceeds precision"):
        bind(column, Decimal("1000.00"))


def test_quantity_keeps_six_decimals() -> None:
    assert bind(Quantity(), Decimal("0.000001")) == Decimal("0.000001")
    with pytest.raises(ValueError):
        bind(Quantity(), Decimal("0.0000001"))


def test_invalid_shape_is_refused() -> None:
    with pytest.raises(ValueError):
        StrictNumeric(2, 2)


def test_result_must_be_decimal() -> None:
    column = Money()
    assert column.process_result_value(Decimal("2.00"), DIALECT) == Decimal("2.00")
    with pytest.raises(TypeError):
        column.process_result_value(2.0, DIALECT)


def test_naive_datetime_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        UTCDateTime().process_bind_param(datetime(2026, 11, 25, 12, 0), DIALECT)


def test_aware_datetime_is_converted_to_utc() -> None:
    tallinn_winter = timezone(timedelta(hours=2))
    value = datetime(2026, 11, 25, 14, 0, tzinfo=tallinn_winter)
    bound = UTCDateTime().process_bind_param(value, DIALECT)
    assert bound == datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    assert bound is not None and bound.utcoffset() == timedelta(0)


def test_result_is_returned_in_utc() -> None:
    value = datetime(2026, 11, 25, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    result = UTCDateTime().process_result_value(value, DIALECT)
    assert result == datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
    assert result is not None and result.tzinfo == UTC
