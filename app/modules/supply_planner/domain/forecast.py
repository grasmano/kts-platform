"""Forecast of regular demand (ARCHITECTURE §9.2 a-d; SUP-07, SUP-08, D-13, D-41):

    F_t = (1 - w)·P_t + w·H·S_m(t)·G_t, then the overrides of their periods.

- ``H`` — mean regular demand of the available weeks among the last ``N`` weeks before the first
  week of the horizon, not before the history starts — the sales start, or else the first week
  with any demand (one-off lines and weeks without the product are left out; unknown availability
  counts as available, D-50). No such week — no ``H``.
- ``S_m`` — the manual coefficient of the month; otherwise from history when at least
  ``HISTORY_WEEKS_FOR_SEASONALITY`` available weeks exist (24 months): the mean of the month's
  weeks over the mean of all weeks; otherwise 1. A week's month is its Thursday's (ISO).
- ``G_t = (1 + g/100)^(t/52)`` with ``g`` in % a year (default 0).
- ``w`` — manual, otherwise ``min(1, available weeks / K)``; no ``H`` — ``w = 0``; no manual plan
  at all — ``w = 1`` (``(1 - w)·P`` with no ``P`` would cut the forecast for no reason, D-70).
- Overrides of a period, in the order given: a value sets ``F_t``, ±units add, ±% multiply. A
  forecast never goes below zero; a cut to zero is reported.

Everything is ``Decimal`` and deterministic; nothing reads a clock.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final

from app.modules.supply_planner.domain.demand import Availability, DemandWeek
from app.modules.supply_planner.domain.plan import month_of_week

ZERO: Final = Decimal(0)
ONE: Final = Decimal(1)
WEEK: Final = timedelta(days=7)
HISTORY_WEEKS_FOR_SEASONALITY: Final = 104


class OverrideKind(StrEnum):
    VALUE = "value"
    UNITS = "units"
    PERCENT = "percent"


@dataclass(frozen=True)
class Override:
    first_week: date
    last_week: date
    kind: OverrideKind
    amount: Decimal


@dataclass(frozen=True)
class Inputs:
    history: Sequence[DemandWeek]
    plan: Mapping[date, Decimal] | None  # None — no manual plan at all
    first_week: date  # the first week of the horizon
    weeks: int
    history_weeks: int  # N
    blend_weeks: int  # K
    sales_start: date | None = None
    manual_seasonality: Sequence[Decimal] | None = None  # 12, January first
    growth_pct: Decimal | None = None
    manual_w: Decimal | None = None
    overrides: Sequence[Override] = ()


@dataclass(frozen=True)
class ForecastWeek:
    week: date
    plan: Decimal
    seasonality: Decimal
    growth: Decimal
    base: Decimal  # before overrides
    forecast: Decimal
    overridden: bool
    cut_to_zero: bool


@dataclass(frozen=True)
class Forecast:
    h: Decimal | None
    available_weeks: int
    w: Decimal
    w_source: str  # "manual", "rule", "no_history", "no_plan"
    seasonality: tuple[Decimal, ...]  # 12 coefficients
    seasonality_source: str  # "manual", "history", "none"
    growth_pct: Decimal
    weeks: list[ForecastWeek] = field(default_factory=list)

    @property
    def no_history(self) -> bool:
        """B13: no week of history to stand on — the plan alone."""
        return self.h is None


def _counted(week: DemandWeek, first: date, last: date, start: date | None) -> bool:
    return (
        first <= week.week <= last
        and week.availability is not Availability.WITHOUT
        and (start is None or week.week >= start - timedelta(days=start.weekday()))
    )


def base_h(
    history: Sequence[DemandWeek], first_week: date, n: int, sales_start: date | None
) -> tuple[Decimal | None, int]:
    """(H, available weeks counted) over the ``n`` weeks before ``first_week``."""
    window_first = first_week - n * WEEK
    window_last = first_week - WEEK
    counted = [w for w in history if _counted(w, window_first, window_last, sales_start)]
    if not counted:
        return None, 0
    return sum((w.regular for w in counted), ZERO) / len(counted), len(counted)


def history_seasonality(
    history: Sequence[DemandWeek], first_week: date, sales_start: date | None
) -> tuple[Decimal, ...] | None:
    """S_m from every available week before ``first_week`` when there are enough of them."""
    counted = [w for w in history if _counted(w, date.min, first_week - WEEK, sales_start)]
    if len(counted) < HISTORY_WEEKS_FOR_SEASONALITY:
        return None
    overall = sum((w.regular for w in counted), ZERO) / len(counted)
    if overall == 0:
        return None
    by_month: dict[int, list[Decimal]] = {}
    for w in counted:
        by_month.setdefault(month_of_week(w.week), []).append(w.regular)
    return tuple(
        (sum(by_month[m], ZERO) / len(by_month[m]) / overall) if m in by_month else ONE
        for m in range(1, 13)
    )


def growth_factor(growth_pct: Decimal, weeks_ahead: int) -> Decimal:
    if growth_pct == 0 or weeks_ahead == 0:
        return ONE
    return (ONE + growth_pct / 100) ** (Decimal(weeks_ahead) / 52)


def _apply(value: Decimal, override: Override) -> Decimal:
    if override.kind is OverrideKind.VALUE:
        return override.amount
    if override.kind is OverrideKind.UNITS:
        return value + override.amount
    return value * (ONE + override.amount / 100)


def history_start(history: Sequence[DemandWeek], sales_start: date | None) -> date | None:
    """Where the pair's history begins: the sales start, or else the first week with any demand.
    Weeks before a product ever sold are no history at all — counted as zero demand they would
    pull ``H`` and the seasonality down (D-70). None — no demand ever and no sales start."""
    if sales_start is not None:
        return sales_start
    sold = [w.week for w in history if w.regular > 0 or w.one_off > 0]
    return min(sold) if sold else None


def forecast(inputs: Inputs) -> Forecast:
    start = history_start(inputs.history, inputs.sales_start)
    if start is None:
        start = inputs.first_week  # nothing ever sold: no week of history counts
    h, available = base_h(inputs.history, inputs.first_week, inputs.history_weeks, start)
    if inputs.manual_seasonality is not None:
        seasonality, s_source = tuple(inputs.manual_seasonality), "manual"
    else:
        found = history_seasonality(inputs.history, inputs.first_week, start)
        seasonality, s_source = (found, "history") if found is not None else ((ONE,) * 12, "none")
    if h is None:
        w, w_source = ZERO, "no_history"
    elif inputs.plan is None:
        # Nothing to blend with: a manual w would cut the forecast for no reason (D-70).
        w, w_source = ONE, "no_plan"
    elif inputs.manual_w is not None:
        w, w_source = inputs.manual_w, "manual"
    else:
        w, w_source = min(ONE, Decimal(available) / inputs.blend_weeks), "rule"
    growth = inputs.growth_pct or ZERO
    weeks: list[ForecastWeek] = []
    for i in range(inputs.weeks):
        week = inputs.first_week + i * WEEK
        p = (inputs.plan or {}).get(week, ZERO)
        s = seasonality[month_of_week(week) - 1]
        g = growth_factor(growth, i)
        base = (ONE - w) * p + (w * h * s * g if h is not None else ZERO)
        value = base
        overridden = False
        for override in inputs.overrides:
            if override.first_week <= week <= override.last_week:
                value = _apply(value, override)
                overridden = True
        cut = value < 0
        weeks.append(ForecastWeek(week, p, s, g, base, max(value, ZERO), overridden, cut))
    return Forecast(h, available, w, w_source, seasonality, s_source, growth, weeks)
