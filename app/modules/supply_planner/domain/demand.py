"""Demand history by week (SUP-04, SUP-05, D-16, D-43, D-50, Q-04, Q-07).

- **Class of a line** — only by the class of its document type (CAT-05): "demand" lines are
  demand; returns, transfers, internal and ignored types are not; a type without a class is "no
  data" and not demand. Channel and customer never exclude a line (D-43). A line marked one-off by
  hand spends stock in history but is not regular demand (B05). Lines linked to a confirmed need
  are one-off too (D-18; marked by the caller, slice 7).
- **Assumptions until Q-04**: the week is the ISO week of the document's business date; a return is
  neither demand nor subtracted from it.
- **Weeks without the product** are left out of the base of ``H`` (B09): a week is without the
  product when the physical stock was zero or less through the whole week by the stock history
  (D-53), or a manual mark of the past covers it. Before the first stock reading availability is
  unknown and counts as available (D-50); such weeks are reported as unknown.
- **Stock for planning** (D-16): available = physical - reserved, or physical, by the setting.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final

ZERO: Final = Decimal(0)
WEEK: Final = timedelta(days=7)


class LineClass(StrEnum):
    REGULAR = "regular"  # demand, counts in H
    ONE_OFF = "one_off"  # demand marked one-off: spends stock, not in H
    RETURN = "return"
    NOT_DEMAND = "not_demand"  # transfer, internal, ignored
    NO_DATA = "no_data"  # the document type has no class yet


class Availability(StrEnum):
    AVAILABLE = "available"
    WITHOUT = "without"  # without the product: left out of H
    UNKNOWN = "unknown"  # before the first stock reading: counts as available


@dataclass(frozen=True)
class SalesLine:
    day: date
    quantity: Decimal
    doc_class: str | None  # the CAT-05 class of the document type; None — not set
    one_off: bool = False


@dataclass(frozen=True)
class StockPeriod:
    """The physical stock from ``start`` until ``end`` (excluded; None — still current)."""

    start: date
    end: date | None
    physical: Decimal


@dataclass(frozen=True)
class Outage:
    """A manual mark: the product was not there from ``start`` to ``end``, both included."""

    start: date
    end: date


@dataclass(frozen=True)
class DemandWeek:
    week: date  # Monday of the ISO week
    regular: Decimal
    one_off: Decimal
    availability: Availability


def week_of(day: date) -> date:
    """Monday of the ISO week of ``day``."""
    return day - timedelta(days=day.weekday())


def classify(line: SalesLine) -> LineClass:
    if line.doc_class is None:
        return LineClass.NO_DATA
    if line.doc_class == "demand":
        return LineClass.ONE_OFF if line.one_off else LineClass.REGULAR
    if line.doc_class == "return":
        return LineClass.RETURN
    return LineClass.NOT_DEMAND


def availability(
    week: date, history: Iterable[StockPeriod], outages: Iterable[Outage]
) -> Availability:
    """Whether the product was there in the week starting on Monday ``week``."""
    last = week + timedelta(days=6)
    # A manual mark of the past covering the whole week; a mark of part of a week leaves the
    # week to the stock history.
    if any(o.start <= week and last <= o.end for o in outages):
        return Availability.WITHOUT
    periods = sorted(history, key=lambda p: p.start)
    if not periods or periods[0].start > week:
        # The stock was not read for the whole week: unknown, counts as available (D-50).
        return Availability.UNKNOWN
    covering = [p for p in periods if p.start <= last and (p.end is None or p.end > week)]
    if covering and all(p.physical <= ZERO for p in covering):
        return Availability.WITHOUT
    return Availability.AVAILABLE


def weekly_history(
    lines: Iterable[SalesLine],
    first_week: date,
    last_week: date,
    history: Iterable[StockPeriod],
    outages: Iterable[Outage],
) -> list[DemandWeek]:
    """Every week from ``first_week`` to ``last_week`` (Mondays, both included), weeks without
    sales too: regular and one-off demand and the availability of each."""
    if first_week.weekday() or last_week.weekday():
        raise ValueError("weeks start on Monday")
    regular: dict[date, Decimal] = {}
    one_off: dict[date, Decimal] = {}
    for line in lines:
        kind = classify(line)
        target = (
            regular if kind is LineClass.REGULAR else one_off if kind is LineClass.ONE_OFF else None
        )
        if target is None:
            continue
        week = week_of(line.day)
        if first_week <= week <= last_week:
            target[week] = target.get(week, ZERO) + line.quantity
    periods = list(history)
    marks = list(outages)
    weeks: list[DemandWeek] = []
    week = first_week
    while week <= last_week:
        weeks.append(
            DemandWeek(
                week,
                regular.get(week, ZERO),
                one_off.get(week, ZERO),
                availability(week, periods, marks),
            )
        )
        week += WEEK
    return weeks


def planning_stock(physical: Decimal, reserved: Decimal, basis: str) -> Decimal:
    """``I_0`` (D-16): "available" — physical minus reserved; "physical" — physical."""
    if basis == "available":
        return physical - reserved
    if basis == "physical":
        return physical
    raise ValueError(basis)


def sales_in_days(lines: Iterable[SalesLine], as_of: date, days: int) -> Decimal:
    """Demand, regular and one-off, of the ``days`` days up to ``as_of`` included: the planning
    table's sales for 30, 90 and 365 days (SUP-14)."""
    start = as_of - timedelta(days=days)
    return sum(
        (
            line.quantity
            for line in lines
            if start < line.day <= as_of
            and classify(line) in (LineClass.REGULAR, LineClass.ONE_OFF)
        ),
        ZERO,
    )
