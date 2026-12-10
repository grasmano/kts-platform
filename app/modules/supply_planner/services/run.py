"""The planning run (WP6 slice 11; SUP-13, D-47, D-49, D-62, SP06, SP11, B07).

``run_all`` calculates every product of the module in every planning warehouse, one pair at a
time with its own commit (memory stays flat, SECURITY_BASELINE §7, 4 GB server), and stores for
each the snapshot of its inputs and its result, each with a hash: the same snapshot gives the
same result (SP06). The run keeps the settings and rules it used and the time of its data; it is
compared with the pair's previous result (the deadline came closer, a risk appeared, an ETA moved
— D-39, B07). A pair that fails — anywhere in reading, calculating or storing — is rolled back to
its savepoint and recorded with the mark "calc_error"; the run goes on.

The snapshot keeps what the result was made of: the values, and for every parameter its version
and origin class (D-61, ARCHITECTURE §9.1), the rules with their status, the sales behind the
30/90/365-day columns. The result's hash is the hash of the very result stored (SP06).

``tick`` (the worker's minute) queues ``supply_planner.recalculate`` when results are out of date:
a data set was read after the last run's data, a recalculation was requested by a change (D-62),
a setting that recalculates changed, the business day changed (the nightly run). Repeated asks
are one queued job (``enqueue``).
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import ROUND_CEILING, Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import BigInteger, and_, any_, bindparam, func, or_, select, update
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import read as catalog_read
from app.core import settings_store
from app.core.audit.models import SettingVersion
from app.core.db import session_scope
from app.core.jobs import JobContext
from app.core.jobs.runner import enqueue
from app.core.types import utc_now
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.domain import demand as demand_domain
from app.modules.supply_planner.domain import needs as needs_domain
from app.modules.supply_planner.domain import pipeline
from app.modules.supply_planner.domain.demand import week_of
from app.modules.supply_planner.models import (
    ContainerTypeVersion,
    FactoryVersion,
    PlanningResult,
    PlanningRun,
)
from app.modules.supply_planner.services import (
    demand,
    forecast,
    needs,
    rates,
    recalc,
    rules,
    sku,
    supply,
)
from app.modules.supply_planner.services.versioning import current_version

logger = logging.getLogger(__name__)

JOB: Final = "supply_planner.recalculate"
DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {"supply_planner.recalculation_requested": ()}
BUSINESS_TZ: Final = ZoneInfo("Europe/Tallinn")
HORIZON: Final = 104
DATASETS: Final = ("stock", "sales", "purchases")
SETTING_KEYS: Final = (
    "supply_planner.stock_basis",
    "supply_planner.history_weeks",
    "supply_planner.blend_weeks",
    "supply_planner.order_window_weeks",
    "supply_planner.default_container_type",
    "supply_planner.similar_reserve_pct",
    "supply_planner.default_reserve_kind",
    "supply_planner.default_reserve_value",
)
STALE_SETTINGS: Final = {
    "stock": "integrations.erply.stale_stock_minutes",
    "sales": "integrations.erply.stale_documents_minutes",
    "purchases": "integrations.erply.stale_documents_minutes",
}
# The quantity column keeps 6 places; the exact quantity stays in the stored result.
QUANTITY_PLACES: Final = Decimal("0.000001")
MAX_PAGE: Final = 500


def business_today(now: datetime | None = None) -> date:
    return (now or utc_now()).astimezone(BUSINESS_TZ).date()


def _source(version: Any) -> dict[str, Any] | None:
    """A version's id and origin class (D-61), for the snapshot."""
    if version is None:
        return None
    return {"version": version.id, "origin": version.origin}


@dataclass(frozen=True)
class Context:
    """What every pair of a run shares: read once."""

    as_of: date
    first_week: date
    settings: dict[str, Any]
    rules: dict[str, rules.RuleState]
    freight_rates: list[Any]
    eur_rates: dict[str, Decimal]
    container_type_id: int | None
    container_volume: Decimal | None
    stale: bool  # documents, or the stock of some planning warehouse of Erply, are stale
    data_time: datetime | None
    documents_stale: bool = False  # sales or purchases: one run for every warehouse
    stock_times: dict[int, datetime | None] | None = None  # warehouse external id -> full read
    stock_limit: timedelta = timedelta(0)
    now: datetime | None = None
    sources: dict[str, Any] | None = None  # versions and classes shared by every pair
    default_factories: dict[int, int] | None = None  # product id -> its default factory

    def stale_stock(self, warehouse: catalog_read.WarehouseFacts) -> bool:
        """The stock of one warehouse is stale past its own last full read (D-61, D-66): a
        failure in another warehouse does not touch it. A warehouse without Erply has a counted
        stock, not a synchronised one."""
        if warehouse.source_system != "erply":
            return False
        moment = (self.stock_times or {}).get(warehouse.external_id)
        return moment is None or self.now is None or self.now - moment > self.stock_limit

    def stale_for(self, warehouse: catalog_read.WarehouseFacts) -> bool:
        if warehouse.source_system != "erply":
            return False
        return self.documents_stale or self.stale_stock(warehouse)


def context(db: Session, as_of: date, now: datetime | None = None) -> Context:
    settings = {key: settings_store.current(db, key) for key in SETTING_KEYS}
    container_id = int(settings["supply_planner.default_container_type"]) or None
    container = (
        current_version(db, ContainerTypeVersion, "container_type_id", container_id)
        if container_id is not None
        else None
    )
    times = erply_read.data_times(db)
    now = now or utc_now()
    documents_stale = False
    for dataset in ("sales", "purchases"):
        moment = times.get(dataset)
        limit = timedelta(minutes=int(settings_store.current(db, STALE_SETTINGS[dataset])))
        if moment is None or now - moment > limit:
            documents_stale = True
    known = [times[d] for d in DATASETS if times.get(d) is not None]
    # The rates and the versions named in the snapshot come from one read (review WP6 verify).
    active_rates = [r for r in rates.current_rates(db) if r.active]
    exchange = rates.exchange_rates(db)
    found = Context(
        as_of=as_of,
        first_week=week_of(as_of),
        settings=settings,
        rules=rules.current(db),
        freight_rates=rates.domain_rates_of(active_rates),
        eur_rates={c: v.eur_per_unit for c, v in exchange.items()},
        container_type_id=container_id if container is not None and container.active else None,
        container_volume=container.volume_m3
        if container is not None and container.active
        else None,
        stale=False,
        data_time=min(known) if len(known) == len(DATASETS) else None,  # type: ignore[type-var]
        documents_stale=documents_stale,
        stock_times=erply_read.warehouse_stock_times(db),
        stock_limit=timedelta(minutes=int(settings_store.current(db, STALE_SETTINGS["stock"]))),
        now=now,
        default_factories=sku.default_factories(db),
        sources={
            "container": _source(container),
            "freight_rates": [_source(r) for r in active_rates],
            "exchange_rates": {c: _source(v) for c, v in exchange.items()},
        },
    )
    stale = documents_stale or any(found.stale_stock(w) for w in sku.planning_warehouses(db))
    return replace(found, stale=stale)


@dataclass(frozen=True)
class Gathered:
    """A pair's inputs, and what the snapshot keeps besides them."""

    inputs: pipeline.PairInputs
    sources: dict[str, Any]
    sales_days: dict[str, Decimal]


def _stock(
    db: Session, product_id: int, warehouse: catalog_read.WarehouseFacts
) -> tuple[Decimal | None, Decimal, dict[str, Any]]:
    """(physical, reserved, where it comes from). A warehouse of Erply: the synchronised stock;
    one without Erply: the stock its planners counted (D-69). None — no data, never zero."""
    if warehouse.source_system == "erply":
        stock = erply_read.stock_now(db, product_id, warehouse.id)
        if stock is None:
            return None, Decimal(0), {"source": "erply", "changed_at": None}
        return (
            stock.physical,
            stock.reserved,
            {"source": "erply", "changed_at": stock.valid_from.isoformat()},
        )
    counted = supply.current_stock(db, product_id, warehouse.id)
    if counted is None:
        return None, Decimal(0), {"source": "manual", "version": None}
    return (
        counted.physical,
        counted.reserved,
        {"source": "manual", **(_source(counted) or {}), "counted_on": counted.counted_on},
    )


def gather(
    db: Session,
    ctx: Context,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
) -> Gathered:
    basis = str(ctx.settings["supply_planner.stock_basis"])
    raw_needs = needs.inputs(db, product, warehouse, ctx.as_of)
    linked = needs_domain.needs_state(
        raw_needs.needs,
        raw_needs.links,
        raw_needs.reserves,
        raw_needs.shipments,
        basis,
        needs.parse_manual(raw_needs.manual),
    ).one_off
    physical, reserved, stock_source = _stock(db, product.id, warehouse)
    params = sku.current(db, product.id)
    in_warehouse = sku.current_in_warehouses(db, product.id).get(warehouse.id)
    # The product's own values win; otherwise the defaults (owner 10.12.2026, D-73 slice 9).
    found = sku.effective(params, product, (ctx.default_factories or {}).get(product.id))
    reserve = sku.reserve_of(in_warehouse, sku.default_reserve(ctx.settings))
    factory = (
        current_version(db, FactoryVersion, "factory_id", found.factory_id)
        if found.factory_id is not None
        else None
    )
    order = sku.order_rule(params, factory)
    route = supply.route_inputs(db, product.id, warehouse.id, found.factory_id)
    own_price = (
        (params.purchase_price, params.currency)
        if params is not None and params.purchase_price is not None and params.currency
        else None
    )
    erply_price = catalog_read.purchase_price(db, product.id)
    currency = ctx.rules["erply_price_currency"].value
    lines = demand.sales_lines(db, product, warehouse, ctx.as_of - timedelta(days=365))
    sales_days = {
        f"sales_{days}": demand_domain.sales_in_days(lines, ctx.as_of, days)
        for days in (30, 90, 365)
    }

    def chosen(source: str) -> dict[str, Any] | None:
        return _source(params if source == "product" else factory if source == "factory" else None)

    # Where every parameter came from, with its version and class (D-61): two equal MOQs, one
    # typed for the product and one confirmed for the factory, stay apart in the snapshot.
    sources = {
        **(ctx.sources or {}),
        "sku": _source(params),
        "sku_warehouse": _source(in_warehouse),
        "factory": _source(factory),
        "factory_from": found.factory_source,
        "package": {"volume": found.volume_source, "weight": found.weight_source},
        "reserve": {"from": reserve.source},
        "moq": {"from": order.moq_source, "version": chosen(order.moq_source)},
        "multiple": {"from": order.multiple_source, "version": chosen(order.multiple_source)},
        "stock": stock_source,
        **route.sources,
        "rules": {
            code: {
                "value": state.value,
                "status": state.status,
                "version": state.version.id if state.version is not None else None,
            }
            for code, state in ctx.rules.items()
        },
    }
    inputs = pipeline.PairInputs(
        product_id=product.id,
        warehouse_id=warehouse.id,
        as_of=ctx.as_of,
        first_week=ctx.first_week,
        horizon=HORIZON,
        physical=physical,
        reserved=reserved,
        stock_basis=basis,
        rule_need=ctx.rules["q32_e"].value,
        rule_forecast=ctx.rules["q32_f"].value,
        forecast=forecast.inputs_of(db, product, warehouse, ctx.first_week, HORIZON, linked),
        needs=raw_needs.needs,
        links=raw_needs.links,
        reserve_lines=raw_needs.reserves,
        shipments=raw_needs.shipments,
        manual_allocations=raw_needs.manual,
        incoming=supply.incoming(db, product, warehouse, ctx.first_week, HORIZON, ctx.as_of),
        reserve_kind=reserve.kind,
        reserve_value=reserve.value,
        moq=order.moq,
        multiple=order.multiple,
        phase_out=params is not None and params.lifecycle == "phase_out",
        window=int(ctx.settings["supply_planner.order_window_weeks"]),
        lead=route.lead,
        calendar=route.calendar,
        lead_missing=route.missing,
        route_id=route.route_id,
        own_price=own_price,
        erply_price=(erply_price, currency)
        if erply_price is not None and own_price is None
        else None,
        eur_rates=ctx.eur_rates,
        rates=ctx.freight_rates,
        container_type_id=ctx.container_type_id,
        container_volume=ctx.container_volume,
        package_volume=found.volume,
        package_assumed=found.package_assumed,
        stale=ctx.stale_for(warehouse),
        similar_tolerance=Decimal(int(ctx.settings["supply_planner.similar_reserve_pct"])) / 100,
    )
    return Gathered(inputs, sources, sales_days)


def _changes(
    previous: PlanningResult | None, result: pipeline.PairResult, etas: dict[str, str]
) -> list[str]:
    """What became worse or moved since the pair's previous result (D-39, B07)."""
    if previous is None:
        return []
    found: list[str] = []
    before_deadline = previous.deadline
    if result.deadline is not None and (
        before_deadline is None or result.deadline < before_deadline
    ):
        found.append("deadline_earlier")
    if result.risk_week is not None and previous.risk_week is None:
        found.append("risk_new")
    elif (
        result.risk_week is not None
        and previous.risk_week is not None
        and result.risk_week < previous.risk_week
    ):
        found.append("risk_earlier")
    before = previous.result.get("etas", {})
    if any(ref in before and before[ref] != eta for ref, eta in etas.items()):
        found.append("eta_moved")
    return found


def _calculate(
    db: Session,
    ctx: Context,
    run_id: int,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    previous: PlanningResult | None,
) -> PlanningResult:
    gathered = gather(db, ctx, product, warehouse)
    inputs = gathered.inputs
    result = pipeline.compute(inputs)
    plain_inputs = pipeline._plain(inputs)
    plain_inputs["sources"] = pipeline._plain(gathered.sources)
    plain_inputs["sales_days"] = pipeline._plain(gathered.sales_days)
    plain_result = pipeline._plain(result)
    etas = {
        f"{i.ref[0]}:{i.ref[1]}": i.eta.isoformat()
        for i in inputs.incoming
        if i.ref is not None and i.eta is not None
    }
    plain_result["etas"] = etas
    # For the planning table (SUP-14): stock, sales of the last days, goods on the way.
    plain_result["table"] = pipeline._plain(
        {
            "physical": inputs.physical,
            "reserved": inputs.reserved if inputs.physical is not None else None,
            "available": (
                inputs.physical - inputs.reserved if inputs.physical is not None else None
            ),
            **gathered.sales_days,
            "in_transit": sum((i.quantity for i in inputs.incoming), Decimal(0)),
        }
    )
    plain_result["incoming"] = pipeline._plain(list(inputs.incoming))
    assumed = rules.assumptions(ctx.rules, result.rules_used)
    plain_result["assumptions"] = assumed
    plain_result["manual_rules"] = rules.manual_choices(ctx.rules, result.rules_used)
    plain_result["sources"] = plain_inputs["sources"]
    flags = sorted(set(result.flags) | ({"assumption"} if assumed else set()))
    plain_result["flags"] = flags
    row = PlanningResult(
        run_id=run_id,
        product_id=product.id,
        warehouse_id=warehouse.id,
        inputs=plain_inputs,
        inputs_hash=pipeline.digest(plain_inputs),
        result=plain_result,
        # The hash of the result as stored, everything shown included (SP06).
        result_hash=pipeline.digest(plain_result),
        risk_week=result.risk_week,
        deadline=result.deadline,
        # Up to the column's places, never below what is needed; exact in ``result``.
        quantity=result.quantity.quantize(QUANTITY_PLACES, rounding=ROUND_CEILING),
        flags=flags,
        changes=_changes(previous, result, etas),
    )
    db.add(row)
    db.flush()
    return row


def _store_pair(
    db: Session,
    ctx: Context,
    run_id: int,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
) -> PlanningResult:
    """Calculate one pair and store its snapshot and result. All of it — reading the previous
    result, the inputs, calculating, storing — runs inside a savepoint: a failure anywhere rolls
    the pair back, the transaction stays usable, and the pair is stored as "calc_error"; the run
    goes on (D-70)."""
    try:
        with db.begin_nested():
            previous = previous_result(db, product.id, warehouse.id, run_id)
            return _calculate(db, ctx, run_id, product, warehouse, previous)
    except Exception as exc:
        logger.error("supply_planner.pair_failed", exc_info=exc)
    failed = PlanningResult(
        run_id=run_id,
        product_id=product.id,
        warehouse_id=warehouse.id,
        inputs={},
        inputs_hash="",
        result={},
        result_hash="",
        quantity=Decimal(0),
        flags=["calc_error"],
        changes=[],
    )
    db.add(failed)
    db.flush()
    return failed


def previous_result(
    db: Session, product_id: int, warehouse_id: int, run_id: int
) -> PlanningResult | None:
    """The pair's latest result before the run ``run_id``, from a full or an immediate run: the
    comparison is with what was last shown for this pair (D-39, B07). A failed calculation is not
    a result to compare with."""
    return db.scalars(
        select(PlanningResult)
        .join(PlanningRun, PlanningRun.id == PlanningResult.run_id)
        .where(
            PlanningRun.status == "done",
            PlanningResult.run_id != run_id,
            PlanningResult.product_id == product_id,
            PlanningResult.warehouse_id == warehouse_id,
            ~PlanningResult.flags.contains(["calc_error"]),
        )
        .order_by(PlanningRun.started_at.desc(), PlanningRun.id.desc())
        .limit(1)
    ).first()


def _new_run(db: Session, ctx: Context, trigger: str, started: datetime, pairs: int) -> PlanningRun:
    run = PlanningRun(
        trigger=trigger[:32],
        as_of=ctx.as_of,
        first_week=ctx.first_week,
        algorithm=pipeline.ALGORITHM,
        started_at=started,
        status="running",
        data_time=ctx.data_time,
        stale=ctx.stale,
        settings={**pipeline._plain(ctx.settings), "_last_version": _settings_version(db) or 0},
        rules={code: {"value": s.value, "status": s.status} for code, s in ctx.rules.items()},
        pairs=pairs,
    )
    db.add(run)
    db.flush()
    return run


def run_all(factory: sessionmaker[Session], trigger: str, now: datetime | None = None) -> int:
    """Calculate every pair; the run's id. The run takes the recalculation requests waiting when
    it starts and closes only those (a change made meanwhile asks anew); a failed run gives them
    back."""
    started = now or utc_now()
    as_of = business_today(started)
    with session_scope(factory) as db:
        # The queue's lock first: a change saved with its request is either seen by the context
        # read below and taken with it, or saved after it and asked anew (review WP6 verify).
        recalc.lock(db)
        ctx = context(db, as_of, started)
        run_id = _new_run(db, ctx, trigger, started, 0).id
        recalc.take(db, run_id)
        pairs = [
            (product, warehouse)
            for product in sku.module_products(db)
            if not product.missing
            for warehouse in sku.planning_warehouses(db)
        ]
    input_hashes: list[str] = []
    result_hashes: list[str] = []
    try:
        for product, warehouse in pairs:
            with session_scope(factory) as db:
                row = _store_pair(db, ctx, run_id, product, warehouse)
                input_hashes.append(row.inputs_hash)
                result_hashes.append(row.result_hash)
        # Closing is part of the run: if it fails, the run is failed and its requests go back.
        with session_scope(factory) as db:
            db.execute(
                update(PlanningRun)
                .where(PlanningRun.id == run_id)
                .values(
                    status="done",
                    finished_at=utc_now(),
                    pairs=len(pairs),
                    inputs_hash=pipeline.digest(input_hashes),
                    results_hash=pipeline.digest(result_hashes),
                )
            )
            recalc.close(db, run_id)
    except Exception:
        with session_scope(factory) as db:
            db.execute(
                update(PlanningRun)
                .where(PlanningRun.id == run_id)
                .values(status="failed", finished_at=utc_now(), error="run_failed")
            )
            recalc.release(db, run_id)
        raise
    return run_id


def latest(db: Session) -> PlanningRun | None:
    """The latest finished full run (an immediate run of one pair is not one)."""
    return db.scalars(
        select(PlanningRun)
        .where(PlanningRun.status == "done", PlanningRun.trigger != "immediate")
        .order_by(PlanningRun.id.desc())
        .limit(1)
    ).first()


def out_of_date(db: Session, now: datetime | None = None) -> str | None:
    """Why the results need a new run, or None (D-47, D-62)."""
    last = latest(db)
    if last is None:
        return "no_run"
    if recalc.waiting(db):
        return "requested"
    times = erply_read.data_times(db)
    if any((moment := times.get(d)) is not None and moment > last.started_at for d in DATASETS):
        return "new_data"
    # By version number, not by time: no clock skew can hide a change (D-62).
    seen = int(last.settings.get("_last_version", 0))
    if (_settings_version(db) or 0) > seen:
        return "settings"
    if last.as_of < business_today(now):
        return "new_day"
    return None


def _settings_version(db: Session) -> int | None:
    return db.scalar(
        select(func.max(SettingVersion.id)).where(SettingVersion.key.in_(SETTING_KEYS))
    )


def tick(db: Session, now: datetime | None = None) -> int | None:
    """Queue a recalculation when results are out of date; the queued job id."""
    reason = out_of_date(db, now)
    if reason is None:
        return None
    return enqueue(db, JOB, {}, requested_by=f"schedule:{reason}")


def make_handler(
    run: Callable[[sessionmaker[Session], str], int] = run_all,
) -> Callable[[JobContext], None]:
    def handler(context: JobContext) -> None:
        context.set_step("run")
        factory = sessionmaker(bind=context.session.get_bind(), expire_on_commit=False)
        run(factory, "job")

    return handler


def _current_ids(db: Session) -> Any:
    """Ids of each pair's current result: the latest full run, overlaid by immediate
    recalculations made after it (D-41); with no full run yet, the immediate results alone — a
    planner's change before the first full run is shown at once (SP01). Of two results of a pair
    the one of the run that started later wins — the newer data: a full run that reaches the
    pair after an immediate recalculation made meanwhile still started earlier."""
    full = latest(db)
    taken: Any = PlanningRun.trigger == "immediate"
    if full is not None:
        # One criterion for choosing and ordering: the run's start, then its id for runs that
        # started at the same moment. An immediate run that started after the full one is newer,
        # whatever its id (review WP6 verify).
        taken = or_(
            PlanningResult.run_id == full.id,
            and_(
                PlanningRun.trigger == "immediate",
                or_(
                    PlanningRun.started_at > full.started_at,
                    and_(PlanningRun.started_at == full.started_at, PlanningRun.id > full.id),
                ),
            ),
        )
    return (
        select(PlanningResult.id)
        .join(PlanningRun, PlanningRun.id == PlanningResult.run_id)
        .where(PlanningRun.status == "done", taken)
        .distinct(PlanningResult.product_id, PlanningResult.warehouse_id)
        .order_by(
            PlanningResult.product_id,
            PlanningResult.warehouse_id,
            PlanningRun.started_at.desc(),
            PlanningRun.id.desc(),
        )
    )


def current_results(db: Session) -> list[PlanningResult]:
    """Each pair's current result (see ``_current_ids``)."""
    ids = _current_ids(db).subquery()
    return list(
        db.scalars(
            select(PlanningResult)
            .where(PlanningResult.id.in_(select(ids.c.id)))
            .order_by(PlanningResult.product_id, PlanningResult.warehouse_id)
        ).all()
    )


def current_result(db: Session, product_id: int, warehouse_id: int) -> PlanningResult | None:
    """One pair's current result, read alone (the card)."""
    ids = (
        _current_ids(db)
        .where(PlanningResult.product_id == product_id, PlanningResult.warehouse_id == warehouse_id)
        .subquery()
    )
    return db.scalars(select(PlanningResult).where(PlanningResult.id.in_(select(ids.c.id)))).first()


def current_run(db: Session) -> PlanningRun | None:
    """What a screen names as "calculated at": the latest full run, or — before the first one —
    the latest immediate recalculation."""
    return (
        latest(db)
        or db.scalars(
            select(PlanningRun)
            .where(PlanningRun.status == "done")
            .order_by(PlanningRun.id.desc())
            .limit(1)
        ).first()
    )


@dataclass(frozen=True)
class TableRow:
    """What the planning table shows of a result: no history, no weekly projection."""

    id: int
    product_id: int
    warehouse_id: int
    risk_week: date | None
    deadline: date | None
    quantity: Decimal
    flags: list[str]
    changes: list[str]
    table: dict[str, Any]
    unavoidable: Any
    unavoidable_from: Any
    unavoidable_to: Any
    cost: dict[str, Any] | None


def table_page(
    db: Session,
    products: Sequence[int],
    *,
    flagged: str = "",
    sort: str = "deadline",
    offset: int = 0,
    limit: int = 100,
) -> tuple[list[TableRow], int]:
    """One page of the planning table, selected, sorted and cut in the database
    (SECURITY_BASELINE §8: server-side paging, limit ≤ 500); only the columns the table shows are
    read. ``products`` — the products shown, in code order (the module's, or one manufacturer's).
    (rows, how many there are in all)."""
    limit = max(1, min(limit, MAX_PAGE))
    order_ids = bindparam("order_ids", list(products), type_=ARRAY(BigInteger))
    ids = _current_ids(db).subquery()
    conditions: list[Any] = [
        PlanningResult.id.in_(select(ids.c.id)),
        PlanningResult.product_id == any_(order_ids),
    ]
    if flagged:
        conditions.append(PlanningResult.flags.contains([flagged]))
    position = func.array_position(order_ids, PlanningResult.product_id)
    if sort == "code":
        order: list[Any] = [position, PlanningResult.warehouse_id]
    elif sort == "quantity":
        order = [PlanningResult.quantity.desc(), position, PlanningResult.warehouse_id]
    elif sort == "risk":
        order = [PlanningResult.risk_week.asc().nulls_last(), position, PlanningResult.warehouse_id]
    else:
        order = [PlanningResult.deadline.asc().nulls_last(), position, PlanningResult.warehouse_id]
    total = db.scalar(select(func.count()).select_from(PlanningResult).where(*conditions)) or 0
    rows = db.execute(
        select(
            PlanningResult.id,
            PlanningResult.product_id,
            PlanningResult.warehouse_id,
            PlanningResult.risk_week,
            PlanningResult.deadline,
            PlanningResult.quantity,
            PlanningResult.flags,
            PlanningResult.changes,
            PlanningResult.result["table"],
            PlanningResult.result["unavoidable"],
            PlanningResult.result["unavoidable_from"],
            PlanningResult.result["unavoidable_to"],
            PlanningResult.result["cost"],
        )
        .where(*conditions)
        .order_by(*order)
        .offset(max(0, offset))
        .limit(limit)
    ).all()
    return [
        TableRow(
            id=row[0],
            product_id=row[1],
            warehouse_id=row[2],
            risk_week=row[3],
            deadline=row[4],
            quantity=row[5],
            flags=row[6],
            changes=row[7],
            table=row[8] or {},
            unavoidable=row[9],
            unavoidable_from=row[10],
            unavoidable_to=row[11],
            cost=row[12],
        )
        for row in rows
    ], int(total)


def recalculate_pair(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    now: datetime | None = None,
) -> PlanningResult:
    """Immediate recalculation of one pair after a change on its card (D-41, SP01), in the same
    transaction as the change: a run of one pair, kept like any other."""
    started = now or utc_now()
    ctx = context(db, business_today(started), started)
    run = _new_run(db, ctx, "immediate", started, 1)
    row = _store_pair(db, ctx, run.id, product, warehouse)
    run.status = "done"
    run.finished_at = utc_now()
    run.inputs_hash = pipeline.digest([row.inputs_hash])
    run.results_hash = pipeline.digest([row.result_hash])
    db.flush()
    return row


def results(db: Session, run_id: int) -> list[PlanningResult]:
    return list(db.scalars(select(PlanningResult).where(PlanningResult.run_id == run_id)).all())


def job_state(db: Session) -> str | None:
    """'running', 'queued' or None for the recalculation job."""
    from app.core.jobs.models import JobRun, JobStatus

    states = set(
        db.scalars(
            select(JobRun.status).where(
                JobRun.job_type == JOB,
                JobRun.status.in_([JobStatus.QUEUED.value, JobStatus.RUNNING.value]),
            )
        )
    )
    if JobStatus.RUNNING.value in states:
        return "running"
    return "queued" if states else None


def finished_at(db: Session, run_id: int) -> datetime | None:
    """When the run of a result finished: the time of the calculation a screen shows (SUP-13)."""
    run = db.get(PlanningRun, run_id)
    return run.finished_at if run is not None else None
