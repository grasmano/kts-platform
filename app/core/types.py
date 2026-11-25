"""Exact column types (D-02, ARCHITECTURE §5.3).

``StrictNumeric`` replaces the SQLite-era ``ScaledDecimal`` of the audit module: PostgreSQL has a
real ``NUMERIC``, so values are stored as decimals. Binding stays strict:

- only ``Decimal`` is accepted; ``float`` and ``int`` are refused so callers stay explicit;
- more fractional digits than the column holds are refused, never rounded silently, because
  rounding at import would hide a discrepancy instead of reporting it;
- values beyond the column's precision are refused before PostgreSQL raises.

``UTCDateTime`` stores ``timestamptz`` and accepts only timezone-aware values (D-21).
"""

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import DateTime, Dialect, Numeric
from sqlalchemy.types import TypeDecorator


def significant_fraction_digits(value: Decimal) -> int:
    """Fractional digits after dropping trailing zeros, counted on the exact digits.

    ``Decimal.normalize()`` would round to the current context precision (28 digits by default),
    so ``1.230000000000000000000000000001`` would look like ``1.23``. Counting on ``as_tuple()``
    never rounds.
    """
    _sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int) or exponent >= 0:
        return 0
    # value = coefficient x 10^exponent; trailing zeros of the coefficient are not significant.
    # Counted on the digit tuple: int() of a long coefficient hits Python's conversion limit.
    if not any(digits):
        return 0
    trailing_zeros = 0
    for digit in reversed(digits):
        if digit:
            break
        trailing_zeros += 1
    return max(0, -exponent - trailing_zeros)


class StrictNumeric(TypeDecorator[Decimal]):
    impl = Numeric
    cache_ok = True

    def __init__(self, precision: int, scale: int) -> None:
        if not 0 <= scale < precision <= 38:
            raise ValueError("expected 0 <= scale < precision <= 38")
        super().__init__(precision=precision, scale=scale, asdecimal=True)
        self.precision = precision
        self.scale = scale
        self._limit = Decimal(10) ** (precision - scale)

    def process_bind_param(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        if not isinstance(value, Decimal):
            raise TypeError(f"expected Decimal, got {type(value).__name__}")
        if not value.is_finite():
            raise ValueError("non-finite decimal")
        if significant_fraction_digits(value) > self.scale:
            raise ValueError(f"more than {self.scale} fractional digits")
        if abs(value) >= self._limit:
            raise ValueError(f"exceeds precision {self.precision}, scale {self.scale}")
        return value

    def process_result_value(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value
        raise TypeError(f"expected Decimal from the database, got {type(value).__name__}")


def Money() -> StrictNumeric:
    """Amounts in a currency: two decimals."""
    return StrictNumeric(14, 2)


def Quantity() -> StrictNumeric:
    """Units, weights and volumes: six decimals."""
    return StrictNumeric(18, 6)


def Rate() -> StrictNumeric:
    """Exchange rates and coefficients: eight decimals."""
    return StrictNumeric(18, 8)


class UTCDateTime(TypeDecorator[datetime]):
    """``timestamptz`` that refuses naive datetimes and always returns UTC."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError("expected a timezone-aware datetime")
        return value.astimezone(UTC)

    def process_result_value(self, value: Any, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if not isinstance(value, datetime):
            raise TypeError(f"expected datetime, got {type(value).__name__}")
        if value.tzinfo is None:
            raise ValueError("database returned a naive datetime for a timestamptz column")
        return value.astimezone(UTC)


def utc_now() -> datetime:
    return datetime.now(UTC)
