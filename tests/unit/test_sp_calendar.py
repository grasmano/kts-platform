"""Factory calendars and lead time by stages (SUP-03, SP03, T17). Every expected date is counted
by hand on a calendar of 2027 (1 February 2027 is a Monday)."""

from datetime import date, timedelta

import pytest

from app.modules.supply_planner.domain.calendar import (
    CalendarError,
    Closure,
    FactoryCalendar,
    LeadTime,
    after_working_days,
    arrival,
    latest_order_date,
)

MON_FRI = FactoryCalendar(frozenset({1, 2, 3, 4, 5}))
MON_SAT = FactoryCalendar(frozenset({1, 2, 3, 4, 5, 6}))
# Chinese New Year 2027 falls on 6 February; the factory is closed 4-14 February.
NEW_YEAR_2027 = Closure(date(2027, 2, 4), date(2027, 2, 14))


def lead(**days: int | None) -> LeadTime:
    values: dict[str, int | None] = {
        "preparation": 0,
        "production": 0,
        "to_port": 0,
        "sea": 0,
        "port_customs": 0,
        "to_warehouse": 0,
        "receiving": 0,
    }
    values.update(days)
    return LeadTime(**values)


def test_working_days_skip_weekends() -> None:
    # Monday 4 January: five working days end on Friday 8, the next stage starts Saturday 9.
    assert after_working_days(MON_FRI, date(2027, 1, 4), 5) == date(2027, 1, 9)
    # From Saturday 9: the first working day is Monday 11; the next stage starts Tuesday 12.
    assert after_working_days(MON_FRI, date(2027, 1, 9), 1) == date(2027, 1, 12)
    assert after_working_days(MON_FRI, date(2027, 1, 9), 0) == date(2027, 1, 9)


def test_a_closure_moves_the_end_of_production_by_its_working_days() -> None:
    """SP03: ten working days from Monday 1 February on a Monday-Saturday factory."""
    # Without the closure: 1-6 February (6 days), 8-11 February (4) -> next stage on 12 February.
    assert after_working_days(MON_SAT, date(2027, 2, 1), 10) == date(2027, 2, 12)
    closed = FactoryCalendar(MON_SAT.weekdays, (NEW_YEAR_2027,))
    # With it: 1-3 February (3), closed 4-14, then 15-20 February (6) and Monday 22 (1).
    assert after_working_days(closed, date(2027, 2, 1), 10) == date(2027, 2, 23)


def test_a_yearly_closure_repeats_and_may_span_the_new_year() -> None:
    golden_week = Closure(date(2026, 10, 1), date(2026, 10, 7), yearly=True)
    year_end = Closure(date(2026, 12, 30), date(2027, 1, 2), yearly=True)
    calendar = FactoryCalendar(frozenset(range(1, 8)), (golden_week, year_end))
    for day in (date(2027, 10, 1), date(2028, 10, 7), date(2028, 12, 31), date(2029, 1, 2)):
        assert not calendar.is_working(day)
    for day in (date(2027, 9, 30), date(2028, 10, 8), date(2028, 12, 29), date(2029, 1, 3)):
        assert calendar.is_working(day)
    once = FactoryCalendar(frozenset(range(1, 8)), (NEW_YEAR_2027,))
    assert once.is_working(date(2028, 2, 6))  # a one-time closure does not repeat


def test_arrival_adds_transport_in_calendar_days() -> None:
    route = lead(preparation=2, production=10, to_port=3, sea=35, port_customs=5, to_warehouse=2)
    # Order Monday 4 January, Monday-Friday factory: preparation 4-5 January -> 6 January;
    # production 6-8, 11-15, 18-19 January (10 days) -> 20 January; transport 45 days -> 6 March.
    assert arrival(date(2027, 1, 4), route, MON_FRI) == date(2027, 3, 6)


def test_the_deadline_is_the_latest_order_day_that_still_arrives_in_time() -> None:
    route = lead(preparation=2, production=10, to_port=3, sea=35, port_customs=5, to_warehouse=2)
    deadline = latest_order_date(date(2027, 3, 6), route, MON_FRI)
    assert deadline == date(2027, 1, 4)
    assert arrival(deadline + timedelta(days=1), route, MON_FRI) > date(2027, 3, 6)


def test_a_closure_moves_the_deadline_earlier() -> None:
    """SP03 / T17: the closure 4-14 February (7 working days of a Monday-Friday factory) moves the
    deadline for arrival on 31 March 2027 earlier."""
    route = lead(production=10, sea=30)
    # No closure: arrival 31 March needs production done by 1 March (the next stage starts on
    # 1 March): ten working days 15-26 February -> order on 15 February.
    assert latest_order_date(date(2027, 3, 31), route, MON_FRI) == date(2027, 2, 15)
    closed = FactoryCalendar(MON_FRI.weekdays, (NEW_YEAR_2027,))
    # With the closure: 15-26 February are open, so the deadline does not move.
    assert latest_order_date(date(2027, 3, 31), route, closed) == date(2027, 2, 15)
    # Arrival 20 March: the sea stage starts by 18 February, so the tenth working day is at the
    # latest 17 February. Without the closure: 4-5, 8-12, 15-17 February -> order on 4 February.
    # With it: 15-17 February (3), then backwards past the closure 3, 2, 1 February and 29, 28,
    # 27, 26 January (7) -> order on 26 January.
    assert latest_order_date(date(2027, 3, 20), route, MON_FRI) == date(2027, 2, 4)
    assert latest_order_date(date(2027, 3, 20), route, closed) == date(2027, 1, 26)


def test_missing_stage_data_is_not_substituted() -> None:
    route = lead(sea=None, receiving=None)
    assert route.missing() == ("sea", "receiving")
    with pytest.raises(ValueError):
        arrival(date(2027, 1, 4), route, MON_FRI)


def test_a_calendar_without_working_days_is_refused() -> None:
    with pytest.raises(CalendarError):
        after_working_days(FactoryCalendar(frozenset()), date(2027, 1, 4), 1)
