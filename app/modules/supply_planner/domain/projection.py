"""Weekly balance, risk and the unavoidable deficit (ARCHITECTURE §9.2 f-h; SUP-10, SUP-11,
SUP-12, D-52, Q-32).

Week t = 0 … n-1: the receipt R_t at the start of the week, demand during it, balances at its end.
Start: S_-1 = max(0, I_0); a negative I_0 (reserved above physical) is goods already promised:
backlog L^0, always carried, served first. Then each week:

    available = S_{t-1} + R_t
    serve L^0, then L^E_{t-1} + E_t, then L^F_{t-1} + F_t            (Q-32: E before F)
    unserved E -> L^E_t if Q-32-E is "deferred", else lost X_t
    unserved F -> L^F_t if Q-32-F is "deferred", else lost X_t
    S_t = what is left;  J_t = S_t - L^0_t - L^E_t - L^F_t

With both rules "deferred" this is exactly J_t = J_{t-1} + R_t - D_t, J_-1 = I_0.

Risk: the first week J_t < reserve_t; the first week of shortage (J_t < 0 or X_t > 0); the largest
shortage of one week (carried demand plus that week's loss); lost demand ΣX; cover — the weeks
before the first shortage. A receipt arriving after the first shortage week is late (SP04).
Unavoidable deficit (D-52): over t = 0 … a_min - 1, the largest U_t = L^0_t + L^E_t + L^F_t +
Σ_{s<=t} X_s, and the first and last weeks with demand unserved in that week — "cannot be
prevented by an order"; it does not choose the order week.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Final

ZERO: Final = Decimal(0)


class Shortfall(StrEnum):
    """Q-32: what happens to demand that cannot be served before goods arrive."""

    DEFERRED = "deferred"  # the customer waits
    LOST = "lost"


@dataclass(frozen=True)
class Week:
    receipt: Decimal  # R_t
    need: Decimal  # E_t (confirmed needs, the rest after links)
    forecast: Decimal  # F_t
    reserve: Decimal  # minimum reserve of the week


@dataclass(frozen=True)
class Balance:
    stock: Decimal  # S_t
    backlog: Decimal  # L^0_t
    deferred_need: Decimal  # L^E_t
    deferred_forecast: Decimal  # L^F_t
    lost: Decimal  # X_t
    balance: Decimal  # J_t
    unmet: Decimal  # U_t: carried demand plus every loss so far (D-52, step h)
    shortage: Decimal  # this week: carried demand plus this week's loss (step g)
    unserved_need: Decimal  # E left unserved this week, carried or lost (Q-32-E engaged)
    unserved_forecast: Decimal  # F left unserved this week (Q-32-F engaged)


@dataclass(frozen=True)
class Risk:
    below_reserve: int | None  # first week J_t < reserve_t
    first_shortage: int | None  # first week J_t < 0 or X_t > 0
    largest_shortage: Decimal  # max U_t
    lost: Decimal  # ΣX
    cover_weeks: int  # weeks before the first shortage (the horizon if none)
    late_receipts: tuple[int, ...]  # weeks of receipts after the first shortage

    @property
    def week(self) -> int | None:
        """The risk week: below the reserve or short, whichever comes first. With demand lost the
        balance never goes below zero, so the shortage itself must count."""
        found = [t for t in (self.below_reserve, self.first_shortage) if t is not None]
        return min(found) if found else None


@dataclass(frozen=True)
class Unavoidable:
    quantity: Decimal
    first_week: int | None
    last_week: int | None
    missed_deadline: bool  # the risk week comes before the earliest possible arrival


def reserve_series(
    kind: str | None, value: Decimal | None, demand: Sequence[Decimal]
) -> list[Decimal] | None:
    """Minimum reserve of each week (D-14): units — the same every week; weeks of cover — the
    demand of the next ``value`` weeks after the week (a part of a week counts by its share; at the
    end of the horizon only the weeks there are). None — no reserve set (no data)."""
    if kind is None or value is None:
        return None
    if kind == "units":
        return [value] * len(demand)
    if kind != "weeks":
        raise ValueError(kind)
    whole = int(value)
    part = value - whole
    series = []
    for t in range(len(demand)):
        ahead = demand[t + 1 : t + 1 + whole]
        cover = sum(ahead, ZERO)
        if part and t + 1 + whole < len(demand):
            cover += demand[t + 1 + whole] * part
        series.append(cover)
    return series


def project(
    opening: Decimal,
    weeks: Sequence[Week],
    rule_need: Shortfall,
    rule_forecast: Shortfall,
) -> list[Balance]:
    stock = max(ZERO, opening)
    backlog = max(ZERO, -opening)
    deferred_need = deferred_forecast = ZERO
    lost_so_far = ZERO
    result: list[Balance] = []
    for week in weeks:
        available = stock + week.receipt
        served = min(available, backlog)
        available -= served
        backlog -= served
        wanted = deferred_need + week.need
        served = min(available, wanted)
        available -= served
        open_need = wanted - served
        wanted = deferred_forecast + week.forecast
        served = min(available, wanted)
        available -= served
        open_forecast = wanted - served
        lost = ZERO
        if rule_need is Shortfall.DEFERRED:
            deferred_need = open_need
        else:
            deferred_need, lost = ZERO, lost + open_need
        if rule_forecast is Shortfall.DEFERRED:
            deferred_forecast = open_forecast
        else:
            deferred_forecast, lost = ZERO, lost + open_forecast
        stock = available
        lost_so_far += lost
        result.append(
            Balance(
                stock,
                backlog,
                deferred_need,
                deferred_forecast,
                lost,
                stock - backlog - deferred_need - deferred_forecast,
                backlog + deferred_need + deferred_forecast + lost_so_far,
                backlog + deferred_need + deferred_forecast + lost,
                open_need,
                open_forecast,
            )
        )
    return result


def risk(
    weeks: Sequence[Week], balances: Sequence[Balance], reserves: Sequence[Decimal] | None
) -> Risk:
    below = next(
        (t for t, b in enumerate(balances) if reserves is not None and b.balance < reserves[t]),
        None,
    )
    shortage = next((t for t, b in enumerate(balances) if b.balance < 0 or b.lost > 0), None)
    late = tuple(
        t for t, w in enumerate(weeks) if shortage is not None and t > shortage and w.receipt > 0
    )
    return Risk(
        below,
        shortage,
        max((b.shortage for b in balances), default=ZERO),
        sum((b.lost for b in balances), ZERO),
        shortage if shortage is not None else len(balances),
        late,
    )


def unavoidable(balances: Sequence[Balance], a_min: int, risk_week: int | None) -> Unavoidable:
    """Unmet demand before the earliest possible arrival ``a_min`` (D-52)."""
    window = list(enumerate(balances[: max(0, a_min)]))
    # The quantity counts every loss so far (U_t); the weeks are those with demand unserved in
    # that very week (carried or lost then), not the weeks after a loss with nothing to serve.
    short = [t for t, b in window if b.shortage > 0]
    return Unavoidable(
        max((b.unmet for _, b in window), default=ZERO),
        short[0] if short else None,
        short[-1] if short else None,
        risk_week is not None and risk_week < a_min,
    )
