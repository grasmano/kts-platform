"""An NBP Web API answer with table A mid rates of one currency over a period (R074i).

The file is the answer exactly as ``api.nbp.pl`` sends it, whether saved by the fetch command or
from a browser::

    {"table": "A", "currency": "euro", "code": "EUR",
     "rates": [{"no": "157/A/NBP/2026", "effectiveDate": "2026-08-14", "mid": 4.2512}, ...]}

Numbers are read straight into ``Decimal``, never through binary float (R002). Anything else is
refused whole: a rate is never guessed from a file that only looks right.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Any

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode

TABLE = "A"
CURRENCY_CODE = re.compile(r"[A-Z]{3}")
# Three-digit running number, table letter, year: "157/A/NBP/2026".
TABLE_NO = re.compile(r"\d{3}/A/NBP/\d{4}")
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
# The rate column holds six decimals (app/db_types.py); NBP prints four, six for small units.
RATE_DECIMALS = 6


@dataclass(frozen=True)
class ParsedRate:
    day: date
    mid: Decimal
    table_no: str


@dataclass(frozen=True)
class ParsedRates:
    currency: str
    rates: list[ParsedRate]
    sha256: str
    # The exact bytes parsed: kept as the evidence the rates came from.
    content: bytes

    @property
    def first_day(self) -> date:
        return self.rates[0].day

    @property
    def last_day(self) -> date:
        return self.rates[-1].day


def parse_rates(source: Path, settings: Settings) -> ParsedRates:
    """Parse a saved answer, or raise AppError naming what is wrong. OSError passes through."""
    if source.stat().st_size > settings.max_upload_bytes:
        raise _unreadable(source, "size")
    content = source.read_bytes()
    return parse_answer(content, source.name)


def parse_answer(content: bytes, name: str) -> ParsedRates:
    try:
        answer = json.loads(content.decode("utf-8-sig"), parse_float=Decimal, parse_int=Decimal)
    except (UnicodeDecodeError, ValueError):
        raise _refused(name, "json") from None
    if not isinstance(answer, dict):
        raise _refused(name, "json")
    if answer.get("table") != TABLE:
        raise _refused(name, "table")
    code = answer.get("code")
    if not isinstance(code, str) or not CURRENCY_CODE.fullmatch(code):
        raise _refused(name, "code")
    rows = answer.get("rates")
    if not isinstance(rows, list) or not rows:
        raise _refused(name, "rates")
    rates = [_rate(row, index, name) for index, row in enumerate(rows)]
    for index, (before, after) in enumerate(pairwise(rates), start=1):
        # The API lists tables in publication order, one per day.
        if after.day <= before.day:
            raise _refused(name, f"rates[{index}].effectiveDate")
    if len({rate.table_no for rate in rates}) != len(rates):
        raise _refused(name, "no")
    return ParsedRates(
        currency=code, rates=rates, sha256=hashlib.sha256(content).hexdigest(), content=content
    )


def _rate(row: Any, index: int, name: str) -> ParsedRate:
    field = f"rates[{index}]"
    if not isinstance(row, dict):
        raise _refused(name, field)
    table_no = row.get("no")
    if not isinstance(table_no, str) or not TABLE_NO.fullmatch(table_no):
        raise _refused(name, f"{field}.no")
    text = row.get("effectiveDate")
    if not isinstance(text, str) or not ISO_DAY.fullmatch(text):
        raise _refused(name, f"{field}.effectiveDate")
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise _refused(name, f"{field}.effectiveDate") from None
    mid = row.get("mid")
    # A quoted number is not what the API sends; a rate needing rounding is refused, not rounded.
    if not isinstance(mid, Decimal) or not mid.is_finite() or mid <= 0:
        raise _refused(name, f"{field}.mid")
    exponent = mid.normalize().as_tuple().exponent
    if isinstance(exponent, int) and exponent < -RATE_DECIMALS:
        raise _refused(name, f"{field}.mid")
    return ParsedRate(day=day, mid=mid, table_no=table_no)


def _refused(name: str, field: str) -> AppError:
    return AppError(ErrorCode.RATES_UNREADABLE, name=name, field=field)


def _unreadable(source: Path, field: str) -> AppError:
    return _refused(source.name, field)
