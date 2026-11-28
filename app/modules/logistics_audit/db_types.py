"""Exact column types of the module (D-02), on the platform's ``StrictNumeric``.

kts-logistics-auditor stored decimals in SQLite as scaled integers (``ScaledDecimal``); PostgreSQL
has a real ``NUMERIC``. Precision and scale stay those of the old columns: a value the old
application refused at import (too many digits, too large) is refused here as well, so the
port does not change what an invoice or a price list may contain.
"""

from app.core.types import StrictNumeric, UTCDateTime, utc_now


def Money() -> StrictNumeric:
    """Amounts in PLN or a price-list currency: two decimals, below 10^10."""
    return StrictNumeric(12, 2)


def Measure() -> StrictNumeric:
    """Weights, dimensions and volumetric results: the product master carries six decimals."""
    return StrictNumeric(12, 6)


def Quantity() -> StrictNumeric:
    """An audit result's weight or money amount: six decimals, room for any imported amount."""
    return StrictNumeric(18, 6)


def Rate() -> StrictNumeric:
    """Exchange rates: NBP table A prints four decimals, six for currencies worth little."""
    return StrictNumeric(12, 6)


def Percent() -> StrictNumeric:
    """Discount percentages; price lists print two decimals ("75.10 %")."""
    return StrictNumeric(7, 4)


__all__ = ["Measure", "Money", "Percent", "Quantity", "Rate", "UTCDateTime", "utc_now"]
