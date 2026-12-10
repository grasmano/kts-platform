"""One product in one warehouse, steps 2a-2k (ARCHITECTURE §9.2), from a snapshot of its inputs.

``PairInputs`` holds everything the calculation reads — already gathered, no database, no clock —
and turns into canonical JSON: the same snapshot gives the same result and the same hash (SP06,
D-10). ``compute`` chains the pure steps: forecast, confirmed needs, receipts, balance with the
Q-32 rules, risk, the unavoidable deficit, the recommendation, cost and freight, and names every
business rule it used (D-49) and everything missing (SP07).
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final

from app.modules.supply_planner.domain import calendar as cal
from app.modules.supply_planner.domain import cost as cost_domain
from app.modules.supply_planner.domain import forecast as fc
from app.modules.supply_planner.domain import freight as fr
from app.modules.supply_planner.domain import needs as nd
from app.modules.supply_planner.domain import projection as pj
from app.modules.supply_planner.domain import receipts as rc
from app.modules.supply_planner.domain import recommendation as rec
from app.modules.supply_planner.domain.demand import planning_stock

ALGORITHM: Final = "wp6-4"
ZERO: Final = Decimal(0)


@dataclass(frozen=True)
class PairInputs:
    product_id: int
    warehouse_id: int
    as_of: date  # the business day of the run
    first_week: date  # Monday of the as-of week
    horizon: int
    # stock (D-16) and rules
    physical: Decimal | None  # None — stock never read
    reserved: Decimal
    stock_basis: str
    rule_need: str
    rule_forecast: str
    # forecast
    forecast: fc.Inputs
    # confirmed needs
    needs: Sequence[nd.Need]
    links: Sequence[nd.Link]
    reserve_lines: Sequence[nd.ReserveLine]
    shipments: Sequence[nd.Shipment]
    manual_allocations: Mapping[str, Sequence[tuple[nd.LineRef, Decimal]]]
    # receipts
    incoming: Sequence[rc.Incoming]
    # reserve, order rules, lead time
    reserve_kind: str | None
    reserve_value: Decimal | None
    moq: Decimal | None
    multiple: Decimal | None
    phase_out: bool
    window: int
    lead: cal.LeadTime | None
    calendar: cal.FactoryCalendar | None
    lead_missing: Sequence[str]
    route_id: int | None
    # money
    own_price: tuple[Decimal, str] | None
    erply_price: tuple[Decimal, str] | None
    eur_rates: dict[str, Decimal]
    rates: Sequence[fr.Rate]
    container_type_id: int | None
    container_volume: Decimal | None
    package_volume: Decimal | None
    stale: bool = False
    similar_tolerance: Decimal = nd.DEFAULT_SIMILAR_TOLERANCE
    # The package rests on Erply's dimensions or weight: the rule Q-27 is used (D-49).
    package_assumed: bool = False


@dataclass(frozen=True)
class WeekRow:
    week: date
    forecast: Decimal
    need: Decimal
    receipt: Decimal
    balance: Decimal | None  # None — the stock was never read: no balance to show (D-61)
    reserve: Decimal
    lost: Decimal | None
    # The components of the week's forecast (SUP-14): the plan P_t, the seasonal coefficient S_t,
    # the growth factor G_t, and the forecast before overrides.
    plan: Decimal = ZERO
    seasonality: Decimal = Decimal(1)
    growth: Decimal = Decimal(1)
    base: Decimal = ZERO


@dataclass(frozen=True)
class PairResult:
    opening: Decimal | None
    h: Decimal | None
    w: Decimal
    w_source: str
    seasonality_source: str
    growth_pct: Decimal
    weeks: list[WeekRow]
    risk_week: date | None
    first_shortage: date | None
    largest_shortage: Decimal
    lost: Decimal
    cover_weeks: int
    late_receipts: list[date]
    a_min: date | None
    unavoidable: Decimal
    unavoidable_from: date | None
    unavoidable_to: date | None
    missed_deadline: bool
    order_week: date | None
    deadline: date | None
    quantity: Decimal
    needed: Decimal
    steps: list[dict[str, Any]]
    cost: dict[str, Any] | None
    flags: list[str]
    rules_used: list[str]
    incomplete: list[str] = field(default_factory=list)


def _plain(value: Any) -> Any:
    """Canonical JSON form: Decimal and date as text, tuples as lists, keys sorted by json."""
    if isinstance(value, Decimal):
        # Equal quantities are one text: 1.50 and 1.5, -0 and 0 (SP06).
        return "0" if value == 0 else format(value.normalize(), "f")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple | frozenset | set):
        items = [_plain(v) for v in value]
        return sorted(items, key=str) if isinstance(value, frozenset | set) else items
    if hasattr(value, "__dataclass_fields__"):
        return _plain(asdict(value))
    return value


def canonical(value: Any) -> str:
    return json.dumps(_plain(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def compute(inputs: PairInputs) -> PairResult:
    first = inputs.first_week
    horizon = inputs.horizon

    def day(index: int | None) -> date | None:
        return None if index is None else first + timedelta(weeks=index)

    rules = {"stock_basis", "demand_types"}
    flags: list[str] = []
    forecast = fc.forecast(inputs.forecast)
    if forecast.no_history:
        flags.append("no_history")
    needs = nd.needs_state(
        inputs.needs,
        inputs.links,
        inputs.reserve_lines,
        inputs.shipments,
        inputs.stock_basis,
        {
            tuple(int(x) for x in key.split(":")): parts  # type: ignore[misc]
            for key, parts in inputs.manual_allocations.items()
        },
        inputs.similar_tolerance,
    )
    # Needs of every warehouse of the product take part in allocating shipments (one shipment
    # may serve reservations of several warehouses); only this pair's needs are its demand.
    own_needs = {n.id for n in inputs.needs if n.warehouse == inputs.warehouse_id}
    if any(link.need in own_needs for link in inputs.links):
        rules.add("reserving_docs")
    need_by_week = [ZERO] * horizon
    for state in needs.needs:
        if state.need.id not in own_needs:
            continue
        index = (state.need.week - first).days // 7
        if index < 0 and state.rest > 0:
            # A need of a past week not yet extinguished: carried into the first week when the
            # rule says "deferred", gone when "lost" (Q-32-E, D-52); either way the rule is used.
            # With the stock unknown no shortfall rule is engaged (D-61, D-70): marked only.
            flags.append("overdue_need")
            if inputs.physical is not None:
                rules.add("q32_e")
                if inputs.rule_need == pj.Shortfall.DEFERRED.value:
                    need_by_week[0] += state.rest
        elif 0 <= index < horizon:
            need_by_week[index] += state.rest
        if state.ambiguous:
            flags.append("ambiguous_shipment")
        if state.conflict:
            # A saved manual allocation the synchronised data made impossible: not applied, the
            # draft stands in until the planner corrects or removes it (review WP6 verify 3).
            flags.append("allocation_conflict")
        if state.possible_double_count:
            flags.append("possible_double_count")
    receipts = rc.by_week(inputs.incoming, horizon)
    if any(i.source == "po" for i in inputs.incoming):
        rules.update({"po_open_qty", "eta"})
    if any(i.week is None for i in inputs.incoming):
        flags.append("no_eta")
    if any(i.eta_passed for i in inputs.incoming):
        flags.append("eta_passed")
    demand = [forecast.weeks[t].forecast + need_by_week[t] for t in range(horizon)]
    reserves = pj.reserve_series(inputs.reserve_kind, inputs.reserve_value, demand)
    incomplete: list[str] = []
    if inputs.physical is None:
        incomplete.append("no_stock")
    if inputs.package_volume is None:
        incomplete.append("no_package")  # SP07: whatever the quantity
    if inputs.package_assumed:
        rules.add("package_dimensions")
    opening = (
        planning_stock(inputs.physical, inputs.reserved, inputs.stock_basis)
        if inputs.physical is not None
        else ZERO
    )
    weeks = [
        pj.Week(
            receipts[t],
            need_by_week[t],
            forecast.weeks[t].forecast,
            (reserves or [ZERO] * horizon)[t],
        )
        for t in range(horizon)
    ]
    balances = pj.project(
        opening, weeks, pj.Shortfall(inputs.rule_need), pj.Shortfall(inputs.rule_forecast)
    )
    known_stock = inputs.physical is not None
    for t, b in enumerate(balances if known_stock else []):
        if b.unserved_need > 0:
            rules.add("q32_e")
        if b.unserved_forecast > 0:
            rules.add("q32_f")
        # The order of service matters only when kinds compete in a week with a shortfall.
        competing = sum(
            1
            for present in (
                (balances[t - 1].backlog if t else max(ZERO, -opening)) > 0,
                weeks[t].need + (balances[t - 1].deferred_need if t else ZERO) > 0,
                weeks[t].forecast + (balances[t - 1].deferred_forecast if t else ZERO) > 0,
            )
            if present
        )
        if competing > 1 and (b.unserved_need > 0 or b.unserved_forecast > 0):
            rules.add("q32_order")
    found = pj.risk(weeks, balances, reserves)
    if found.week is not None:
        flags.append("risk")
    if found.late_receipts:
        flags.append("late_receipt")
    a_min: int | None = None
    arrival: date | None = None
    if inputs.lead is not None and inputs.calendar is not None and not inputs.lead_missing:
        rules.add("lead_time_days")
        try:
            arrival = cal.arrival(inputs.as_of, inputs.lead, inputs.calendar)
            a_min = cost_domain.arrival_week(arrival, first)
        except cal.CalendarError:
            incomplete.append("no_working_day")
    else:
        incomplete.extend(inputs.lead_missing or ["no_lead_time"])
    deficit = pj.unavoidable(balances, a_min if a_min is not None else 0, found.week)
    if deficit.missed_deadline:
        flags.append("missed_deadline")
    if inputs.physical is None:
        # No stock read: I_0 is unknown, not zero (D-61); nothing that depends on it is shown.
        found = pj.Risk(None, None, ZERO, ZERO, 0, ())
        deficit = pj.Unavoidable(ZERO, None, None, False)
        flags = [f for f in flags if f not in ("risk", "late_receipt", "missed_deadline")]
    result = (
        rec.recommend(
            opening,
            [b.balance for b in balances],
            receipts,
            demand,
            reserves,
            a_min,
            inputs.window,
            inputs.moq,
            inputs.multiple,
            inputs.phase_out,
        )
        if inputs.physical is not None
        else rec.Recommendation(None, ZERO, ZERO, ZERO, (), (rec.Step("no_stock"),))
    )
    if result.quantity > 0:
        rules.add("moq_multiple")
    incomplete.extend(x for x in result.incomplete if x not in incomplete)
    # SP07: a missing MOQ or multiple is named whatever the quantity — also when no order is
    # calculated at all (no stock, a product phased out).
    for missing, value in (("no_moq", inputs.moq), ("no_multiple", inputs.multiple)):
        if value is None and missing not in incomplete:
            incomplete.append(missing)
    deadline = None
    cost_view: dict[str, Any] | None = None
    if result.order_week is not None and inputs.lead is not None and inputs.calendar is not None:
        deadline = cost_domain.order_deadline(
            result.order_week, first, inputs.lead, inputs.calendar
        )
        if result.quantity > 0:
            departure = cost_domain.departure_day(deadline, inputs.lead, inputs.calendar)
            # Without a route or a default container type no rate can be looked up: named as
            # such, not as "no rate" (owner, UAT of Gate 5).
            gap = "no_route" if inputs.route_id is None else "no_container"
            freight = fr.FreightPerUnit(None, None, None, gap)
            if inputs.route_id is not None and inputs.container_type_id is not None:
                freight = fr.freight_per_unit(
                    inputs.rates,
                    inputs.route_id,
                    inputs.container_type_id,
                    departure,
                    inputs.package_volume,
                    inputs.container_volume,
                )
                rules.add("freight_basis")
            estimate = cost_domain.estimate(
                result.quantity, inputs.own_price, inputs.erply_price, inputs.eur_rates, freight
            )
            if estimate.price_source == "erply":
                rules.add("erply_price_currency")  # Erply's price has no currency (D-70)
            cost_view = _plain(asdict(estimate))
    if inputs.stale:
        flags.append("stale")
    if incomplete:
        flags.append("incomplete")
    return PairResult(
        opening=opening if inputs.physical is not None else None,
        h=forecast.h,
        w=forecast.w,
        w_source=forecast.w_source,
        seasonality_source=forecast.seasonality_source,
        growth_pct=forecast.growth_pct,
        weeks=[
            WeekRow(
                first + timedelta(weeks=t),
                forecast.weeks[t].forecast,
                need_by_week[t],
                receipts[t],
                balances[t].balance if known_stock else None,
                weeks[t].reserve,
                balances[t].lost if known_stock else None,
                forecast.weeks[t].plan,
                forecast.weeks[t].seasonality,
                forecast.weeks[t].growth,
                forecast.weeks[t].base,
            )
            for t in range(horizon)
        ],
        risk_week=day(found.week),
        first_shortage=day(found.first_shortage),
        largest_shortage=found.largest_shortage,
        lost=found.lost,
        cover_weeks=found.cover_weeks,
        late_receipts=[first + timedelta(weeks=t) for t in found.late_receipts],
        a_min=day(a_min),
        unavoidable=deficit.quantity,
        unavoidable_from=day(deficit.first_week),
        unavoidable_to=day(deficit.last_week),
        missed_deadline=deficit.missed_deadline,
        order_week=day(result.order_week),
        deadline=deadline,
        quantity=result.quantity,
        needed=result.needed,
        steps=[{"code": s.code, **_plain(s.values)} for s in result.steps],
        cost=cost_view,
        flags=sorted(set(flags)),
        rules_used=sorted(rules),
        incomplete=incomplete,
    )
