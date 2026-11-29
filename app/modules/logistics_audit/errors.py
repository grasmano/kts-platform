"""Error codes of the module (ported from kts-logistics-auditor, R045).

E2xxx are the module's own, kept from the old application so that the operator's
instructions stay valid. The E1xxx codes repeat core codes with the same value: such a
member *is* the core code (``app.core.errors`` resolves it by value) and keeps the core text.

Gone with the desktop: port, launcher, backend-outdated and foreign-origin codes (the platform
serves and protects the module), backup codes (the platform backs up, WP8). ``ANALYSIS_BUSY``
moved from E1105 into the module range: E2050.

The texts live in the module catalogue under ``logistics_audit.error.<code>``; the composition
root registers the codes (``register``). ``AppError`` is the platform's.
"""

from enum import StrEnum
from typing import Final

from app.core.errors import AppError, register_error_codes

__all__ = ["CATALOG_PREFIX", "HTTP_STATUS", "AppError", "ErrorCode", "register"]

CATALOG_PREFIX: Final = "logistics_audit."


class ErrorCode(StrEnum):
    INTERNAL = "E1000"
    DATABASE_UNAVAILABLE = "E1001"
    NOT_FOUND = "E1002"
    VALIDATION_FAILED = "E1003"
    RATE_LIMITED = "E1008"
    FILE_TOO_LARGE = "E2001"
    NOT_A_WORKBOOK = "E2002"
    ARCHIVE_SUSPICIOUS = "E2003"
    MACROS_NOT_ALLOWED = "E2004"
    SCHEMA_MISMATCH = "E2005"
    TOTALS_MISMATCH = "E2006"
    GROUPING_BROKEN = "E2007"
    FORMULA_WITHOUT_VALUE = "E2008"
    TOO_MANY_ROWS = "E2009"
    WORKBOOK_UNREADABLE = "E2010"
    VALUE_INVALID = "E2011"
    NOT_AWAITING_REVIEW = "E2012"
    REPLACE_WOULD_DROP = "E2013"
    ORDER_DAY_UNKNOWN = "E2014"
    DUPLICATE_ARTICLE = "E2015"
    SHEETS_MISMATCH = "E2016"
    FILE_CHANGED = "E2017"
    FILE_LOCKED = "E2018"
    TARIFF_UNREADABLE = "E2019"
    TARIFF_FORMAT_UNSUPPORTED = "E2020"
    TARIFF_VERSION_MIXED = "E2021"
    TARIFF_PRICE_MISMATCH = "E2022"
    TARIFF_BANDS_BROKEN = "E2023"
    TARIFF_CHARGE_UNKNOWN = "E2024"
    TARIFF_CHARGE_INCONSISTENT = "E2025"
    TARIFF_LABEL_TAKEN = "E2026"
    TARIFF_NOT_DRAFT = "E2027"
    TARIFF_START_TAKEN = "E2028"
    TARIFF_EMPTY = "E2029"
    TOLERANCE_INVALID = "E2030"
    TOLERANCE_CHARGE_UNKNOWN = "E2031"
    TOLERANCE_MISSING = "E2032"
    RATES_UNREADABLE = "E2033"
    RATES_CONFLICT = "E2034"
    RATES_FETCH_FAILED = "E2035"
    RATES_PERIOD_INVALID = "E2036"
    RATES_NOT_PUBLISHED = "E2037"
    SURCHARGE_INVALID = "E2038"
    SURCHARGE_OVERLAP = "E2039"
    INVOICE_NOT_LOADED = "E2040"
    FILE_KIND_UNKNOWN = "E2041"
    NO_INVOICE_CHOSEN = "E2042"
    INVOICE_CHOSEN_TWICE = "E2043"
    FILE_NOT_LOADED = "E2044"
    TAX_INVOICE_NOT_CHECKED = "E2045"
    RETENTION_INVALID = "E2049"
    # E1105 in the old application; renumbered into the module range.
    ANALYSIS_BUSY = "E2050"


HTTP_STATUS: dict[ErrorCode, int] = {
    ErrorCode.INTERNAL: 500,
    ErrorCode.DATABASE_UNAVAILABLE: 503,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.NOT_A_WORKBOOK: 415,
    ErrorCode.ARCHIVE_SUSPICIOUS: 422,
    ErrorCode.MACROS_NOT_ALLOWED: 422,
    ErrorCode.SCHEMA_MISMATCH: 422,
    ErrorCode.TOTALS_MISMATCH: 422,
    ErrorCode.GROUPING_BROKEN: 422,
    ErrorCode.FORMULA_WITHOUT_VALUE: 422,
    ErrorCode.TOO_MANY_ROWS: 422,
    ErrorCode.WORKBOOK_UNREADABLE: 422,
    ErrorCode.VALUE_INVALID: 422,
    ErrorCode.NOT_AWAITING_REVIEW: 409,
    ErrorCode.REPLACE_WOULD_DROP: 409,
    ErrorCode.ORDER_DAY_UNKNOWN: 422,
    ErrorCode.DUPLICATE_ARTICLE: 422,
    ErrorCode.SHEETS_MISMATCH: 422,
    ErrorCode.FILE_CHANGED: 409,
    ErrorCode.FILE_LOCKED: 409,
    ErrorCode.TARIFF_UNREADABLE: 422,
    ErrorCode.TARIFF_FORMAT_UNSUPPORTED: 422,
    ErrorCode.TARIFF_VERSION_MIXED: 422,
    ErrorCode.TARIFF_PRICE_MISMATCH: 422,
    ErrorCode.TARIFF_BANDS_BROKEN: 422,
    ErrorCode.TARIFF_CHARGE_UNKNOWN: 422,
    ErrorCode.TARIFF_CHARGE_INCONSISTENT: 422,
    ErrorCode.TARIFF_LABEL_TAKEN: 409,
    ErrorCode.TARIFF_NOT_DRAFT: 409,
    ErrorCode.TARIFF_START_TAKEN: 409,
    ErrorCode.TARIFF_EMPTY: 422,
    ErrorCode.TOLERANCE_INVALID: 422,
    ErrorCode.TOLERANCE_CHARGE_UNKNOWN: 422,
    ErrorCode.TOLERANCE_MISSING: 500,
    ErrorCode.RATES_UNREADABLE: 422,
    ErrorCode.RATES_CONFLICT: 409,
    ErrorCode.RATES_FETCH_FAILED: 502,
    ErrorCode.RATES_PERIOD_INVALID: 422,
    ErrorCode.RATES_NOT_PUBLISHED: 404,
    ErrorCode.SURCHARGE_INVALID: 422,
    ErrorCode.SURCHARGE_OVERLAP: 409,
    ErrorCode.INVOICE_NOT_LOADED: 422,
    ErrorCode.FILE_KIND_UNKNOWN: 422,
    ErrorCode.NO_INVOICE_CHOSEN: 422,
    ErrorCode.INVOICE_CHOSEN_TWICE: 422,
    ErrorCode.FILE_NOT_LOADED: 422,
    ErrorCode.TAX_INVOICE_NOT_CHECKED: 422,
    ErrorCode.RETENTION_INVALID: 422,
    ErrorCode.ANALYSIS_BUSY: 409,
}


def register() -> None:
    """Make the module's own codes (E2xxx) known to the platform's error handler."""
    register_error_codes(
        {code: status for code, status in HTTP_STATUS.items() if code.value.startswith("E2")},
        CATALOG_PREFIX,
    )
