"""What, how much and when to order (ARCHITECTURE §9.2 i-k; SUP-12, D-51, D-52, D-68, SP13).

From the balance of step f (``J_t``, with all known receipts and the Q-32 rules):

    J'_{a_min-1} = J_{a_min-1}  (I_0 when a_min = 0);  J'_t = J'_{t-1} + R_t - D_t for t >= a_min
    a = the first t >= a_min with J'_t < reserve_t;  none in the horizon — no order
    W = weeks a … a + window - 1;  Q = max(0, max_{t in W}(reserve_t - J'_t))
    Q > 0: up to the MOQ, then up to the order multiple; every rounding and the surplus shown

With Q the balance J'_t + Q >= reserve_t >= 0 in every week of W, so nothing is lost there and J'
is exact; with less the week of the maximum falls short. In weeks a_min … a-1, J' >= reserve >= 0.

Missing inputs are named, never substituted (SUP-02, SP07): without ``a_min`` there is no order
week or quantity; without MOQ or multiple the quantity is not rounded; without a reserve the
calculation uses 0 and says so. Every such case marks the recommendation "cannot be calculated
fully". A product being phased out gets no new recommendation (SUP-01).
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Final

ZERO: Final = Decimal(0)


@dataclass(frozen=True)
class Step:
    """One step of the explanation: a code and its values (shown in the user's language)."""

    code: str
    values: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Recommendation:
    order_week: int | None  # a
    quantity: Decimal  # after rounding; 0 — no order
    needed: Decimal  # Q before rounding
    surplus: Decimal  # rounded - Q
    incomplete: tuple[str, ...]  # what keeps it from being complete
    steps: tuple[Step, ...]


def ceil_to(value: Decimal, multiple: Decimal) -> Decimal:
    """The least multiple of ``multiple`` not below ``value``, exactly: the number of multiples
    is found in whole numbers (no rounded quotient, no correcting loop), and the product is
    taken with enough digits to be exact (review WP6 verify)."""
    quotient = Fraction(value) / Fraction(multiple)
    count = -((-quotient.numerator) // quotient.denominator)
    digits = len(str(abs(count))) + len(multiple.as_tuple().digits) + 2
    with localcontext() as ctx:
        ctx.prec = max(ctx.prec, digits)
        return Decimal(count) * multiple


def recommend(
    opening: Decimal,
    balances: Sequence[Decimal],  # J_t of step f
    receipts: Sequence[Decimal],
    demand: Sequence[Decimal],  # D_t = F_t + E_t
    reserves: Sequence[Decimal] | None,
    a_min: int | None,
    window: int,
    moq: Decimal | None,
    multiple: Decimal | None,
    phase_out: bool = False,
) -> Recommendation:
    horizon = len(balances)
    steps: list[Step] = []
    incomplete: list[str] = []
    if phase_out:
        return Recommendation(None, ZERO, ZERO, ZERO, (), (Step("phase_out"),))
    if reserves is None:
        incomplete.append("no_reserve")
        steps.append(Step("no_reserve"))
        reserves = [ZERO] * horizon
    # MOQ and multiple are inputs of a complete recommendation even when no order is needed now
    # (SP07): their absence is named whatever the quantity.
    if moq is None:
        incomplete.append("no_moq")
    if multiple is None:
        incomplete.append("no_multiple")
    if a_min is None:
        incomplete.append("no_lead_time")
        steps.append(Step("no_lead_time"))
        return Recommendation(None, ZERO, ZERO, ZERO, tuple(incomplete), tuple(steps))
    if a_min >= horizon:
        steps.append(Step("arrival_beyond_horizon", {"a_min": a_min}))
        return Recommendation(None, ZERO, ZERO, ZERO, tuple(incomplete), tuple(steps))
    trajectory: list[Decimal] = []
    previous = balances[a_min - 1] if a_min > 0 else opening
    steps.append(Step("start", {"a_min": a_min, "balance": previous}))
    for t in range(a_min, horizon):
        previous = previous + receipts[t] - demand[t]
        trajectory.append(previous)
    order_week = next(
        (a_min + i for i, j in enumerate(trajectory) if j < reserves[a_min + i]), None
    )
    if order_week is None:
        steps.append(Step("no_order"))
        return Recommendation(None, ZERO, ZERO, ZERO, tuple(incomplete), tuple(steps))
    last = min(horizon, order_week + max(1, window))
    gaps = [(reserves[t] - trajectory[t - a_min], t) for t in range(order_week, last)]
    needed, peak = max(gaps)
    needed = max(ZERO, needed)
    steps.append(
        Step(
            "need",
            {
                "order_week": order_week,
                "window_end": last - 1,
                "peak_week": peak,
                "reserve": reserves[peak],
                "balance": trajectory[peak - a_min],
                "quantity": needed,
            },
        )
    )
    for t in range(a_min, last):
        if receipts[t]:
            steps.append(Step("receipt", {"week": t, "quantity": receipts[t]}))
    quantity = needed
    if needed > 0:
        if moq is None:
            steps.append(Step("no_moq"))
        elif quantity < moq:
            steps.append(Step("moq", {"before": quantity, "after": moq}))
            quantity = moq
        if multiple is None:
            steps.append(Step("no_multiple"))
        else:
            rounded = ceil_to(quantity, multiple)
            if rounded != quantity:
                steps.append(
                    Step("multiple", {"before": quantity, "after": rounded, "multiple": multiple})
                )
                quantity = rounded
        if quantity != needed:
            steps.append(Step("surplus", {"quantity": quantity - needed}))
    return Recommendation(
        order_week, quantity, needed, quantity - needed, tuple(incomplete), tuple(steps)
    )
