"""Internal check of the base forecast on history (SUP-16, D-50, FQ01).

For each product x warehouse and each past reference week ``r``: the history is cut at ``r`` by
business date (only weeks before ``r``), the same steps 2a-2d give the base forecast ``H·S·G`` (no
plan and no overrides existed then: ``w = 1``; growth is not restored, so ``G = 1``), and its sums
over 4, 8, 13 and 26 weeks are compared with the regular demand that followed (one-off excluded).

Metrics: WAPE = Σ|F - A| / ΣA, bias = Σ(F - A) / ΣA, the same for the naive method (the plain
mean of the 13 weeks before ``r`` x h), and under-forecast at the lead-time horizon: the share of
cases with F < A and the shortfall Σ(A - F) in units and in % of ΣA. A case whose history before
``r`` has weeks of zero sales with unknown availability is marked and reported apart.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from app.modules.supply_planner.domain import forecast as fc
from app.modules.supply_planner.domain.demand import Availability, DemandWeek

ZERO: Final = Decimal(0)
HORIZONS: Final = (4, 8, 13, 26)
NAIVE_WEEKS: Final = 13


@dataclass(frozen=True)
class Case:
    key: str  # product code x warehouse, for the report
    group: str  # the manufacturer
    reference: date
    forecast: dict[int, Decimal]  # horizon -> Σ F
    naive: dict[int, Decimal]
    actual: dict[int, Decimal]
    lead_weeks: int
    lead_forecast: Decimal | None  # None — the lead time reaches beyond the known actuals
    lead_actual: Decimal | None
    unknown_availability: bool


def case(
    key: str,
    group: str,
    history: Sequence[DemandWeek],
    reference: date,
    n: int,
    lead_weeks: int,
    sales_start: date | None = None,
) -> Case | None:
    """None when there is not enough history before ``reference`` (N weeks) or after (26), or the
    product had no history at all before it (nothing to base a forecast on)."""
    before = [w for w in history if w.week < reference]
    span = max(max(HORIZONS), lead_weeks)
    after = [w for w in history if reference <= w.week < reference + timedelta(weeks=span)]
    # N weeks of history count from where the pair's history starts (D-70), not from the first
    # week asked for.
    start = fc.history_start(before, sales_start)
    if start is None:
        return None  # no history before the reference date: no base forecast to check
    if sum(1 for w in before if w.week >= start - timedelta(days=start.weekday())) < n:
        return None
    if len(after) < max(HORIZONS):
        return None
    result = fc.forecast(
        fc.Inputs(
            history=before,
            plan=None,
            first_week=reference,
            weeks=span,
            history_weeks=n,
            blend_weeks=1,
            sales_start=sales_start,
        )
    )
    if result.h is None:
        return None
    forecast = [w.forecast for w in result.weeks]
    actual = [w.regular for w in after]
    last = [w.regular for w in before[-NAIVE_WEEKS:]]
    naive_week = sum(last, ZERO) / len(last) if last else ZERO
    unknown = any(
        w.availability is Availability.UNKNOWN and w.regular == 0 and w.one_off == 0
        for w in before[-n:]
    )
    known = len(after) >= lead_weeks
    return Case(
        key,
        group,
        reference,
        {h: sum(forecast[:h], ZERO) for h in HORIZONS},
        {h: naive_week * h for h in HORIZONS},
        {h: sum(actual[:h], ZERO) for h in HORIZONS},
        lead_weeks,
        sum(forecast[:lead_weeks], ZERO) if known else None,
        sum(actual[:lead_weeks], ZERO) if known else None,
        unknown,
    )


@dataclass(frozen=True)
class Metrics:
    cases: int
    wape: Decimal | None
    bias: Decimal | None
    naive_wape: Decimal | None
    naive_bias: Decimal | None


def metrics(cases: Sequence[Case], horizon: int) -> Metrics:
    actual = sum((c.actual[horizon] for c in cases), ZERO)
    if not cases or actual == 0:
        return Metrics(len(cases), None, None, None, None)
    error = sum((abs(c.forecast[horizon] - c.actual[horizon]) for c in cases), ZERO)
    bias = sum((c.forecast[horizon] - c.actual[horizon] for c in cases), ZERO)
    naive_error = sum((abs(c.naive[horizon] - c.actual[horizon]) for c in cases), ZERO)
    naive_bias = sum((c.naive[horizon] - c.actual[horizon] for c in cases), ZERO)
    return Metrics(
        len(cases), error / actual, bias / actual, naive_error / actual, naive_bias / actual
    )


@dataclass(frozen=True)
class UnderForecast:
    cases: int
    share: Decimal | None  # of cases with F < A
    units: Decimal  # Σ (A - F) where F < A
    percent: Decimal | None  # of Σ A


def under_forecast(cases: Sequence[Case]) -> UnderForecast:
    """Over the cases whose whole lead time has known actuals."""
    cases = [c for c in cases if c.lead_forecast is not None and c.lead_actual is not None]
    short = [c for c in cases if c.lead_forecast < c.lead_actual]  # type: ignore[operator]
    actual = sum((c.lead_actual for c in cases if c.lead_actual is not None), ZERO)
    units = sum(
        (c.lead_actual - c.lead_forecast for c in short),  # type: ignore[operator]
        ZERO,
    )
    return UnderForecast(
        len(cases),
        Decimal(len(short)) / len(cases) if cases else None,
        units,
        units / actual if actual else None,
    )
