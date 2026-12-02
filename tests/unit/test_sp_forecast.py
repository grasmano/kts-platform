"""Forecast of regular demand (D-13; SP01, SP02, B08, B09, B13). Every expected value is
calculated by hand. 1 March 2027 is a Monday; the week of 28 February 2028 has its Thursday on
2 March, so it is a March week too."""

from datetime import date, timedelta
from decimal import Decimal

from app.modules.supply_planner.domain.demand import Availability, DemandWeek
from app.modules.supply_planner.domain.forecast import (
    Inputs,
    Override,
    OverrideKind,
    base_h,
    forecast,
    history_seasonality,
)

D = Decimal
START = date(2027, 3, 1)
A, WITHOUT, UNKNOWN = Availability.AVAILABLE, Availability.WITHOUT, Availability.UNKNOWN


def week(offset: int) -> date:
    return START + timedelta(weeks=offset)


HISTORY = [
    DemandWeek(week(-4), D(10), D(0), A),
    DemandWeek(week(-3), D(0), D(0), WITHOUT),  # B09: no product, left out of H
    DemandWeek(week(-2), D(14), D(500), A),  # the one-off 500 never counts
    DemandWeek(week(-1), D(12), D(0), UNKNOWN),  # unknown availability counts (D-50)
]
# Manual seasonality: March 1.5, April 0.8, other months 1.
SEASONS = [D(1), D(1), D("1.5"), D("0.8")] + [D(1)] * 8


def inputs(**changes: object) -> Inputs:
    values: dict[str, object] = {
        "history": HISTORY,
        "plan": {week(i): D(20) for i in range(60)},
        "first_week": START,
        "weeks": 53,
        "history_weeks": 4,
        "blend_weeks": 6,
        "manual_seasonality": SEASONS,
        "growth_pct": D(10),
    }
    values.update(changes)
    return Inputs(**values)  # type: ignore[arg-type]


def test_h_counts_available_weeks_only() -> None:
    """H = (10 + 14 + 12) / 3 = 12 over 3 available weeks (B09)."""
    assert base_h(HISTORY, START, 4, None) == (D(12), 3)
    # A sales start on 17 February leaves only the last two weeks: (14 + 12) / 2 = 13.
    assert base_h(HISTORY, START, 4, date(2027, 2, 17)) == (D(13), 2)


def test_sp02_manual_seasonality_and_growth_by_the_formula() -> None:
    """w = min(1, 3 / 6) = 0.5. Week 0 (March, G = 1): 0.5·20 + 0.5·12·1.5·1 = 19. Week 52 (March,
    G = 1.1^(52/52) = 1.1): 0.5·20 + 0.5·12·1.5·1.1 = 19.9. Week 5 (5 April, April):
    0.5·20 + 0.5·12·0.8·1.1^(5/52)."""
    result = forecast(inputs())
    assert (result.h, result.available_weeks, result.w, result.w_source) == (
        D(12),
        3,
        D("0.5"),
        "rule",
    )
    assert result.seasonality_source == "manual"
    assert result.weeks[0].forecast == D(19)
    assert result.weeks[52].forecast == D("19.9")
    april = result.weeks[5]
    assert april.seasonality == D("0.8")
    assert april.forecast == D(10) + D(6) * D("0.8") * D("1.1") ** (D(5) / 52)


def test_b08_demand_that_grew_raises_h_and_the_forecast() -> None:
    grown = [DemandWeek(w.week, w.regular * 2, w.one_off, w.availability) for w in HISTORY]
    before, after = forecast(inputs()), forecast(inputs(history=grown))
    assert after.h == D(24) and after.weeks[0].forecast > before.weeks[0].forecast


def test_b13_no_history_the_plan_alone() -> None:
    empty = forecast(inputs(history=[DemandWeek(week(-1), D(0), D(0), WITHOUT)]))
    assert empty.no_history and empty.w == 0 and empty.w_source == "no_history"
    assert empty.weeks[0].forecast == D(20)


def test_no_plan_means_history_alone() -> None:
    """No manual plan: w = 1, F = H·S·G; week 0 = 12·1.5 = 18."""
    result = forecast(inputs(plan=None))
    assert (result.w, result.w_source) == (D(1), "no_plan")
    assert result.weeks[0].forecast == D(18)


def test_manual_w_wins() -> None:
    result = forecast(inputs(manual_w=D("0.25")))
    # 0.75·20 + 0.25·12·1.5 = 15 + 4.5 = 19.5
    assert (result.w_source, result.weeks[0].forecast) == ("manual", D("19.5"))


def test_sp01_overrides_act_only_in_their_period() -> None:
    """Without growth every March week's base is 19."""
    result = forecast(
        inputs(
            growth_pct=D(0),
            overrides=[
                Override(week(0), week(0), OverrideKind.UNITS, D(-25)),  # 19 - 25 -> cut to 0
                Override(week(1), week(1), OverrideKind.PERCENT, D(10)),  # 19 x 1.1 = 20.9
                Override(week(2), week(3), OverrideKind.VALUE, D(7)),
            ],
        )
    )
    first, second, third, fourth, fifth = result.weeks[:5]
    assert (first.forecast, first.cut_to_zero, first.base) == (D(0), True, D(19))
    assert second.forecast == D("20.9") and second.overridden
    assert third.forecast == fourth.forecast == D(7)
    assert fifth.forecast == fifth.base and not fifth.overridden


def test_seasonality_from_history_needs_104_available_weeks() -> None:
    """104 weeks before 1 March 2027: December weeks sold 20, the others 10 -> S_December is
    exactly twice S_January; with 103 weeks there is no seasonality from history."""
    weeks = [
        DemandWeek(w, D(20) if (w + timedelta(days=3)).month == 12 else D(10), D(0), A)
        for w in (START - timedelta(weeks=i) for i in range(1, 105))
    ]
    found = history_seasonality(weeks, START, None)
    assert found is not None and found[11] == 2 * found[0]
    assert history_seasonality(weeks[:103], START, None) is None
    result = forecast(inputs(history=weeks, manual_seasonality=None, plan=None, history_weeks=104))
    assert result.seasonality_source == "history"


def test_weeks_before_the_first_sale_are_no_history() -> None:
    """Ten silent weeks of unknown availability, then 12 a week for 4 weeks: H = 12 over the four
    weeks since the first sale, not (0 x 10 + 12 x 4) / 14 (D-70)."""
    silent = [DemandWeek(week(-14 + i), D(0), D(0), UNKNOWN) for i in range(10)]
    selling = [DemandWeek(week(-4 + i), D(12), D(0), UNKNOWN) for i in range(4)]
    result = forecast(inputs(history=silent + selling, history_weeks=14, plan=None))
    assert (result.h, result.available_weeks) == (D(12), 4)
