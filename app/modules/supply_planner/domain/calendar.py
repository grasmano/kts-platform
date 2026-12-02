"""Factory calendars and lead time by stages (SUP-03, SUP-12, D-52, D-62, Q-26).

A route's lead time is a chain of stages. The factory's stages — preparation and production — run
in the factory's working days: its working weekdays, minus closures (holidays, Chinese New Year;
a closure may repeat every year on the same dates). Every later stage — to the port, sea, port
and customs, to the warehouse, receiving — runs in calendar days (ARCHITECTURE §9.2 h; port and
carrier calendars are outside V1). Which stages run in working days is an assumption until Q-26
is answered (D-70).

``arrival`` is the forward calculation (``a_min``: the earliest arrival when ordering on a day);
``latest_order_date`` is the backward one (the order deadline): the latest day whose arrival is
not after the needed day. It searches the forward calculation itself, so both always agree.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final

DAY: Final = timedelta(days=1)
# A calendar with working days finds one within any span this long; beyond it there are none.
MAX_SCAN_DAYS: Final = 3 * 366
# How far back the deadline is searched: longer than any lead time of a route.
MAX_LEAD_DAYS: Final = 3 * 366


class CalendarError(ValueError):
    """The calendar has no working day where one is needed (every day closed)."""


@dataclass(frozen=True)
class Closure:
    """Closed from ``start`` to ``end``, both included. ``yearly``: the same month and day every
    year (a range over the new year, such as 30 December to 2 January, is allowed)."""

    start: date
    end: date
    yearly: bool = False

    def covers(self, day: date) -> bool:
        if not self.yearly:
            return self.start <= day <= self.end
        first = (self.start.month, self.start.day)
        last = (self.end.month, self.end.day)
        here = (day.month, day.day)
        if first <= last:
            return first <= here <= last
        return here >= first or here <= last  # over the new year


@dataclass(frozen=True)
class FactoryCalendar:
    """``weekdays``: ISO numbers of working weekdays (1 = Monday … 7 = Sunday)."""

    weekdays: frozenset[int]
    closures: tuple[Closure, ...] = ()

    def is_working(self, day: date) -> bool:
        return day.isoweekday() in self.weekdays and not any(c.covers(day) for c in self.closures)


@dataclass(frozen=True)
class LeadTime:
    """Days of each stage of a route; ``None`` — no data (SUP-02: nothing is substituted)."""

    preparation: int | None
    production: int | None
    to_port: int | None
    sea: int | None
    port_customs: int | None
    to_warehouse: int | None
    receiving: int | None

    def missing(self) -> tuple[str, ...]:
        """Names of the stages without data, in route order."""
        return tuple(name for name, value in self._stages() if value is None)

    def _stages(self) -> tuple[tuple[str, int | None], ...]:
        return (
            ("preparation", self.preparation),
            ("production", self.production),
            ("to_port", self.to_port),
            ("sea", self.sea),
            ("port_customs", self.port_customs),
            ("to_warehouse", self.to_warehouse),
            ("receiving", self.receiving),
        )


def after_working_days(calendar: FactoryCalendar, start: date, days: int) -> date:
    """The day after ``days`` working days, counted from ``start`` itself: the next stage starts
    then. Zero days — ``start``."""
    if days < 0:
        raise ValueError("days")
    day = start
    left = days
    idle = 0
    while left > 0:
        if calendar.is_working(day):
            left -= 1
            idle = 0
        else:
            idle += 1
            if idle > MAX_SCAN_DAYS:
                raise CalendarError("no working day")
        day += DAY
    return day


def arrival(order_day: date, lead: LeadTime, calendar: FactoryCalendar) -> date:
    """The day the goods ordered on ``order_day`` are received at the warehouse and usable."""
    if lead.missing():
        raise ValueError("incomplete lead time")
    assert lead.preparation is not None and lead.production is not None
    day = after_working_days(calendar, order_day, lead.preparation)
    day = after_working_days(calendar, day, lead.production)
    transport = (
        (lead.to_port or 0)
        + (lead.sea or 0)
        + (lead.port_customs or 0)
        + (lead.to_warehouse or 0)
        + (lead.receiving or 0)
    )
    return day + timedelta(days=transport)


def latest_order_date(needed: date, lead: LeadTime, calendar: FactoryCalendar) -> date:
    """The latest order day whose arrival is not after ``needed``. ``arrival`` never moves
    earlier when the order day moves later, so the latest such day is found by bisection."""
    low = needed - timedelta(days=MAX_LEAD_DAYS)
    if arrival(low, lead, calendar) > needed:
        raise CalendarError("lead time too long")
    high = needed  # arrival(needed) > needed unless the whole lead time is zero
    if arrival(high, lead, calendar) <= needed:
        return high
    # Invariant: arrival(low) <= needed < arrival(high).
    while (high - low).days > 1:
        middle = low + timedelta(days=(high - low).days // 2)
        if arrival(middle, lead, calendar) <= needed:
            low = middle
        else:
            high = middle
    return low
