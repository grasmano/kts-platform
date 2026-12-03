"""Metrics of a delivery variant (ARCHITECTURE §9.2 "Метрики варианта поставки"; SUP-18, SP15,
D-68, Q-36).

Steps f-g on the run's forecast with the draft's receipts replaced by hypothetical ones (quantity
and arrival week of the variant's route). Result:

- arrival week; the first week of shortage (J_t < 0 or X_t > 0) and the largest unmet demand;
- surplus over the reserve at the arrival week, in units and in weeks of cover (the demand of the
  following weeks it would serve, the last one by its share);
- frozen capital: Σ over the weeks from arrival of max(0, J_t - reserve_t) x unit price — value x
  weeks; the peak value of that surplus;
- holding cost = frozen capital x rate % a year / 52.

No money value of a shortage (D-68: the price of a lost sale belongs to future Pricing).
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Final

from app.modules.supply_planner.domain.projection import Shortfall, Week, project, risk

ZERO: Final = Decimal(0)
WEEKS_A_YEAR: Final = Decimal(52)


@dataclass(frozen=True)
class Delivery:
    week: int
    quantity: Decimal


@dataclass(frozen=True)
class Metrics:
    arrival_week: int | None
    first_shortage: int | None
    shortage: Decimal
    surplus: Decimal  # units over the reserve at the arrival week
    surplus_weeks: Decimal  # weeks of cover of that surplus
    capital_weeks: Decimal | None  # value x weeks; None — no price
    peak_capital: Decimal | None
    holding_cost: Decimal | None  # None — no price or no rate


def _cover(surplus: Decimal, demand: Sequence[Decimal]) -> Decimal:
    weeks = ZERO
    left = surplus
    for d in demand:
        if left <= 0:
            break
        if d <= 0:
            weeks += 1
            continue
        if left >= d:
            weeks += 1
            left -= d
        else:
            weeks += left / d
            left = ZERO
    return weeks


def metrics(
    opening: Decimal,
    weeks: Sequence[Week],
    deliveries: Sequence[Delivery],
    reserves: Sequence[Decimal],
    rules: tuple[Shortfall, Shortfall],
    unit_price: Decimal | None,
    holding_rate_pct: Decimal | None,
) -> Metrics:
    """``weeks`` carry the receipts other than the draft's; ``deliveries`` are the variant's."""
    extra = [ZERO] * len(weeks)
    for delivery in deliveries:
        if 0 <= delivery.week < len(weeks):
            extra[delivery.week] += delivery.quantity
    planned = [
        Week(w.receipt + extra[t], w.need, w.forecast, w.reserve) for t, w in enumerate(weeks)
    ]
    balances = project(opening, planned, *rules)
    found = risk(planned, balances, reserves)
    arrival = min((d.week for d in deliveries if 0 <= d.week < len(weeks)), default=None)
    surplus = surplus_weeks = ZERO
    capital: Decimal | None = None
    peak: Decimal | None = None
    holding: Decimal | None = None
    if arrival is not None:
        surplus = max(ZERO, balances[arrival].balance - reserves[arrival])
        demand_after = [w.need + w.forecast for w in planned[arrival + 1 :]]
        surplus_weeks = _cover(surplus, demand_after)
        excess = [
            max(ZERO, balances[t].balance - reserves[t]) for t in range(arrival, len(planned))
        ]
        if unit_price is not None:
            capital = sum(excess, ZERO) * unit_price
            peak = max(excess, default=ZERO) * unit_price
            if holding_rate_pct is not None:
                holding = capital * holding_rate_pct / 100 / WEEKS_A_YEAR
    return Metrics(
        arrival,
        found.first_shortage,
        found.largest_shortage,
        surplus,
        surplus_weeks,
        capital,
        peak,
        holding,
    )


@dataclass(frozen=True)
class Totals:
    """A variant's metrics over its lines: the earliest arrival and first shortage, the sums of
    the rest; a money sum is None when any line has none (nothing is substituted)."""

    arrival_week: int | None
    first_shortage: int | None
    shortage: Decimal
    surplus: Decimal
    capital_weeks: Decimal | None
    peak_capital: Decimal | None
    holding_cost: Decimal | None


def totals(found: Sequence[Metrics | None]) -> Totals:
    """None in ``found`` — a line without metrics (no result, no stock): the money sums are then
    unknown, never the sum of the others shown as the whole (review WP7)."""

    def earliest(values: Sequence[int | None]) -> int | None:
        known = [v for v in values if v is not None]
        return min(known) if known else None

    def money(values: Sequence[Decimal | None]) -> Decimal | None:
        if not values or any(v is None for v in values):
            return None
        return sum((v for v in values if v is not None), ZERO)

    known = [m for m in found if m is not None]
    if len(known) != len(found):
        return Totals(
            earliest([m.arrival_week for m in known]),
            earliest([m.first_shortage for m in known]),
            sum((m.shortage for m in known), ZERO),
            sum((m.surplus for m in known), ZERO),
            None,
            None,
            None,
        )
    found = known
    return Totals(
        earliest([m.arrival_week for m in found]),
        earliest([m.first_shortage for m in found]),
        sum((m.shortage for m in found), ZERO),
        sum((m.surplus for m in found), ZERO),
        money([m.capital_weeks for m in found]),
        money([m.peak_capital for m in found]),
        money([m.holding_cost for m in found]),
    )
