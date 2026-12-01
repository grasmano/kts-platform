"""Error codes of the Erply integration (E3xxx) and the Erply error numbers behind them.

The Erply numbers come from the official error list (https://learn-api.erply.com/error-codes,
read 30.11.2026); an Erply number not listed here is E3010 with the number as a parameter. The
texts live in the integration's catalogue under ``erply.error.<code>``.
"""

from enum import StrEnum
from typing import Final

from app.core.errors import register_error_codes

CATALOG_PREFIX: Final = "erply."


class ErplyError(StrEnum):
    ACCOUNT_FORMAT = "E3001"
    LOGIN_FAILED = "E3002"
    USER_BLOCKED = "E3003"
    ACCOUNT_NOT_FOUND = "E3004"
    NO_API_ACCESS = "E3005"
    NO_RIGHTS = "E3006"
    QUOTA_EXCEEDED = "E3007"
    UNREACHABLE = "E3008"
    REQUEST_NOT_ALLOWED = "E3009"
    ERPLY_ERROR = "E3010"
    RIGHTS_NOT_MARKED = "E3011"
    CATALOG_NOT_READY = "E3012"
    INCOMPLETE_ANSWER = "E3013"
    ACCOUNT_CHANGE_REFUSED = "E3014"


HTTP_STATUS: Final[dict[StrEnum, int]] = {
    ErplyError.ACCOUNT_FORMAT: 422,
    ErplyError.LOGIN_FAILED: 422,
    ErplyError.USER_BLOCKED: 422,
    ErplyError.ACCOUNT_NOT_FOUND: 422,
    ErplyError.NO_API_ACCESS: 422,
    ErplyError.NO_RIGHTS: 422,
    ErplyError.QUOTA_EXCEEDED: 503,
    ErplyError.UNREACHABLE: 503,
    ErplyError.REQUEST_NOT_ALLOWED: 500,
    ErplyError.ERPLY_ERROR: 502,
    ErplyError.RIGHTS_NOT_MARKED: 409,
    ErplyError.CATALOG_NOT_READY: 409,
    ErplyError.INCOMPLETE_ANSWER: 502,
    ErplyError.ACCOUNT_CHANGE_REFUSED: 409,
}

# Erply error number -> our code. 1050 username or password missing, 1051 login failed, 1053 no
# password set; 1052 blocked after failed logins; 1001 account not found, 1220 account deleted;
# 1065 user without API access, 1006 call not available on the account, 1201 IP not allowed;
# 1060 no viewing rights, 1064 no access to the location; 1002 hourly request quota exceeded.
ERPLY_CODES: Final[dict[int, ErplyError]] = {
    1050: ErplyError.LOGIN_FAILED,
    1051: ErplyError.LOGIN_FAILED,
    1053: ErplyError.LOGIN_FAILED,
    1052: ErplyError.USER_BLOCKED,
    1001: ErplyError.ACCOUNT_NOT_FOUND,
    1220: ErplyError.ACCOUNT_NOT_FOUND,
    1065: ErplyError.NO_API_ACCESS,
    1006: ErplyError.NO_API_ACCESS,
    1201: ErplyError.NO_API_ACCESS,
    1060: ErplyError.NO_RIGHTS,
    1064: ErplyError.NO_RIGHTS,
    1002: ErplyError.QUOTA_EXCEEDED,
}

# Session errors: the client signs in again once and repeats the request. 1054 session expired,
# 1055 session key invalid, 1056 session key too old, 1009 no authentication parameters.
SESSION_CODES: Final = frozenset({1054, 1055, 1056, 1009})


def register() -> None:
    register_error_codes(HTTP_STATUS, CATALOG_PREFIX)
