"""Manual plan tools (SUP-06, B13, D-13 ``P``): weeks are ISO weeks by their Monday.

A plan is a mapping week -> quantity. Tools build or change it:

- an annual volume spread over the 52 weeks from a start week, evenly or by monthly shares (a
  week belongs to the month of its Thursday, the ISO rule);
- nothing before the sales start;
- a copy of another product's plan or history profile times a coefficient (analog, B13);
- a value set over a range of weeks.

Quantities are rounded down to ``PLACES`` decimal places; the remainder goes to the last week with
a share, so a spread always sums to the volume exactly and no week goes negative.
"""

from collections.abc import Mapping, Sequence
from datetime import date, timedelta
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal
from typing import Final

ZERO: Final = Decimal(0)
WEEK: Final = timedelta(days=7)
PLACES: Final = Decimal("0.000001")
WEEKS_A_YEAR: Final = 52
HORIZON: Final = 104

Plan = dict[date, Decimal]


def weeks_from(first: date, count: int) -> list[date]:
    if first.weekday():
        raise ValueError("weeks start on Monday")
    return [first + i * WEEK for i in range(count)]


def month_of_week(week: date) -> int:
    """The month of the week's Thursday (ISO)."""
    return (week + timedelta(days=3)).month


def _round(value: Decimal) -> Decimal:
    return value.quantize(PLACES, rounding=ROUND_HALF_UP)


def _with_remainder(total: Decimal, parts: list[tuple[date, Decimal]]) -> Plan:
    """Parts rounded down; what rounding left (never negative) goes to the last week with a share,
    so the sum is exact, no week is negative and a month without a share stays empty."""
    plan = {week: value.quantize(PLACES, rounding=ROUND_DOWN) for week, value in parts}
    carriers = [week for week, value in parts if value > 0]
    if carriers:
        plan[carriers[-1]] += total - sum(plan.values(), ZERO)
    return plan


def spread_even(total: Decimal, first: date, weeks: int = WEEKS_A_YEAR) -> Plan:
    if total < 0:
        raise ValueError("total")
    days = weeks_from(first, weeks)
    return _with_remainder(total, [(w, total / weeks) for w in days])


def spread_by_months(
    total: Decimal, first: date, shares: Sequence[Decimal], weeks: int = WEEKS_A_YEAR
) -> Plan:
    """``shares``: 12 shares of the year, January first, summing to 1 (100 %). A month's share is
    spread evenly over its weeks within the span; a month without weeks in the span gives its
    share to none, so the shares are rescaled over the months present."""
    if total < 0:
        raise ValueError("total")
    if len(shares) != 12 or any(s < 0 for s in shares) or sum(shares, ZERO) != Decimal(1):
        raise ValueError("shares")
    days = weeks_from(first, weeks)
    by_month: dict[int, list[date]] = {}
    for week in days:
        by_month.setdefault(month_of_week(week), []).append(week)
    present = sum((shares[m - 1] for m in by_month), ZERO)
    if present == 0:
        raise ValueError("shares")
    parts = [
        (
            week,
            total * shares[month_of_week(week) - 1] / present / len(by_month[month_of_week(week)]),
        )
        for week in days
    ]
    return _with_remainder(total, parts)


def from_start(plan: Mapping[date, Decimal], start: date) -> Plan:
    """Nothing before the week of the sales start (the week containing ``start`` keeps its
    value)."""
    first = start - timedelta(days=start.weekday())
    return {w: (q if w >= first else ZERO) for w, q in plan.items()}


def scaled(profile: Mapping[date, Decimal], coefficient: Decimal, shift_weeks: int = 0) -> Plan:
    """A copy of a profile times a coefficient, moved by whole weeks (an analog's last year as
    this year's plan: ``shift_weeks=52``)."""
    if coefficient < 0:
        raise ValueError("coefficient")
    return {w + shift_weeks * WEEK: _round(q * coefficient) for w, q in profile.items()}


def set_range(plan: Mapping[date, Decimal], first: date, last: date, value: Decimal) -> Plan:
    """``value`` in every week from ``first`` to ``last`` (Mondays, both included)."""
    if value < 0:
        raise ValueError("value")
    if first.weekday() or last.weekday() or last < first:
        raise ValueError("range")
    result = dict(plan)
    week = first
    while week <= last:
        result[week] = value
        week += WEEK
    return result


def within(plan: Mapping[date, Decimal], first: date, weeks: int = HORIZON) -> Plan:
    """The plan inside the horizon, every week present (zero where the plan has none)."""
    return {w: plan.get(w, ZERO) for w in weeks_from(first, weeks)}
