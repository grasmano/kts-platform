"""The planning run (WP6 slice 11; SUP-13, D-47, D-49, D-62, SP06, SP11, B07).

``run_all`` calculates every product of the module in every planning warehouse, one pair at a
time with its own commit (memory stays flat, SECURITY_BASELINE §7, 4 GB server), and stores for
each the snapshot of its inputs and its result, each with a hash: the same snapshot gives the
same result (SP06). The run keeps the settings and rules it used and the time of its data; it is
compared with the previous run per pair (the deadline came closer, a risk appeared, an ETA moved —
D-39, B07). A pair that fails is recorded with the mark "calc_error" and the run goes on.

``tick`` (the worker's minute) queues ``supply_planner.recalculate`` when results are out of date:
a data set was read after the last run's data, a recalculation was requested by a change (D-62),
a setting that recalculates changed, the business day changed (the nightly run). Repeated asks
are one queued job (``enqueue``).
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, update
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
    RecalcRequest,
)
from app.modules.supply_planner.services import (
    demand,
    forecast,
    needs,
    rates,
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
)
STALE_SETTINGS: Final = {
    "stock": "integrations.erply.stale_stock_minutes",
    "sales": "integrations.erply.stale_documents_minutes",
    "purchases": "integrations.erply.stale_documents_minutes",
}


def business_today(now: datetime | None = None) -> date:
    return (now or utc_now()).astimezone(BUSINESS_TZ).date()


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
    stale: bool
    data_time: datetime | None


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
    stale = False
    for dataset, key in STALE_SETTINGS.items():
        moment = times.get(dataset)
        limit = timedelta(minutes=int(settings_store.current(db, key)))
        if moment is None or now - moment > limit:
            stale = True
    known = [times[d] for d in DATASETS if times.get(d) is not None]
    return Context(
        as_of=as_of,
        first_week=week_of(as_of),
        settings=settings,
        rules=rules.current(db),
        freight_rates=rates.domain_rates(db),
        eur_rates={c: v.eur_per_unit for c, v in rates.exchange_rates(db).items()},
        container_type_id=container_id if container is not None and container.active else None,
        container_volume=container.volume_m3
        if container is not None and container.active
        else None,
        stale=stale,
        data_time=min(known) if len(known) == len(DATASETS) else None,  # type: ignore[type-var]
    )


def gather(
    db: Session,
    ctx: Context,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
) -> pipeline.PairInputs:
    basis = str(ctx.settings["supply_planner.stock_basis"])
    raw_needs = needs.inputs(db, product, warehouse)
    linked = needs_domain.needs_state(
        raw_needs.needs,
        raw_needs.links,
        raw_needs.reserves,
        raw_needs.shipments,
        basis,
        {tuple(int(x) for x in k.split(":")): v for k, v in raw_needs.manual.items()},  # type: ignore[misc]
    ).one_off
    stock = erply_read.stock_now(db, product.id, warehouse.id)
    params = sku.current(db, product.id)
    in_warehouse = sku.current_in_warehouses(db, product.id).get(warehouse.id)
    factory = (
        current_version(db, FactoryVersion, "factory_id", params.factory_id)
        if params is not None and params.factory_id is not None
        else None
    )
    order = sku.order_rule(params, factory)
    route = supply.route_inputs(db, product.id, warehouse.id)
    own_price = (
        (params.purchase_price, params.currency)
        if params is not None and params.purchase_price is not None and params.currency
        else None
    )
    erply_price = catalog_read.purchase_price(db, product.id)
    currency = ctx.rules["erply_price_currency"].value
    return pipeline.PairInputs(
        product_id=product.id,
        warehouse_id=warehouse.id,
        as_of=ctx.as_of,
        first_week=ctx.first_week,
        horizon=HORIZON,
        physical=stock.physical if stock is not None else None,
        reserved=stock.reserved if stock is not None else Decimal(0),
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
        reserve_kind=in_warehouse.reserve_kind if in_warehouse else None,
        reserve_value=in_warehouse.reserve_value if in_warehouse else None,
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
        package_volume=params.pack_volume_m3 if params is not None else None,
        stale=ctx.stale,
        similar_tolerance=Decimal(int(ctx.settings["supply_planner.similar_reserve_pct"])) / 100,
    )


def _changes(
    previous: PlanningResult | None, result: pipeline.PairResult, etas: dict[str, str]
) -> list[str]:
    """What became worse or moved since the previous run (D-39, B07)."""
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


def _store_pair(
    db: Session,
    ctx: Context,
    run_id: int,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    previous: PlanningResult | None,
) -> PlanningResult:
    """Calculate one pair and store its snapshot and result; a failure is stored as
    "calc_error" and never stops the run (ERP-09 alike)."""
    try:
        inputs = gather(db, ctx, product, warehouse)
        result = pipeline.compute(inputs)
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
    plain_inputs = pipeline._plain(inputs)
    plain_result = pipeline._plain(result)
    etas = {
        f"{i.ref[0]}:{i.ref[1]}": i.eta.isoformat()
        for i in inputs.incoming
        if i.ref is not None and i.eta is not None
    }
    plain_result["etas"] = etas
    # For the planning table (SUP-14): stock, sales of the last days, goods on the way.
    lines = demand.sales_lines(db, product, warehouse, ctx.as_of - timedelta(days=365))
    plain_result["table"] = pipeline._plain(
        {
            "physical": inputs.physical,
            "reserved": inputs.reserved if inputs.physical is not None else None,
            "available": (
                inputs.physical - inputs.reserved if inputs.physical is not None else None
            ),
            "sales_30": demand_domain.sales_in_days(lines, ctx.as_of, 30),
            "sales_90": demand_domain.sales_in_days(lines, ctx.as_of, 90),
            "sales_365": demand_domain.sales_in_days(lines, ctx.as_of, 365),
            "in_transit": sum((i.quantity for i in inputs.incoming), Decimal(0)),
        }
    )
    plain_result["incoming"] = pipeline._plain(list(inputs.incoming))
    assumed = rules.assumptions(ctx.rules, result.rules_used)
    plain_result["assumptions"] = assumed
    flags = sorted(set(result.flags) | ({"assumption"} if assumed else set()))
    row = PlanningResult(
        run_id=run_id,
        product_id=product.id,
        warehouse_id=warehouse.id,
        inputs=plain_inputs,
        inputs_hash=pipeline.digest(plain_inputs),
        result=plain_result,
        result_hash=pipeline.digest(result),
        risk_week=result.risk_week,
        deadline=result.deadline,
        quantity=result.quantity,
        flags=flags,
        changes=_changes(previous, result, etas),
    )
    db.add(row)
    db.flush()
    return row


def run_all(factory: sessionmaker[Session], trigger: str, now: datetime | None = None) -> int:
    """Calculate every pair; the run's id."""
    started = now or utc_now()
    as_of = business_today(started)
    with session_scope(factory) as db:
        ctx = context(db, as_of, started)
        run = PlanningRun(
            trigger=trigger[:32],
            as_of=as_of,
            first_week=ctx.first_week,
            algorithm=pipeline.ALGORITHM,
            started_at=started,
            status="running",
            data_time=ctx.data_time,
            stale=ctx.stale,
            settings={
                **pipeline._plain(ctx.settings),
                "_last_version": _settings_version(db) or 0,
            },
            rules={code: {"value": s.value, "status": s.status} for code, s in ctx.rules.items()},
            pairs=0,
        )
        db.add(run)
        db.flush()
        run_id = run.id
        previous_run = db.scalar(
            select(PlanningRun.id)
            .where(PlanningRun.status == "done", PlanningRun.id != run_id)
            .order_by(PlanningRun.id.desc())
            .limit(1)
        )
        pairs = [
            (product, warehouse)
            for product in sku.module_products(db)
            if not product.missing
            for warehouse in sku.planning_warehouses(db)
        ]
    input_hashes: list[str] = []
    result_hashes: list[str] = []
    for product, warehouse in pairs:
        with session_scope(factory) as db:
            previous = (
                db.scalars(
                    select(PlanningResult).where(
                        PlanningResult.run_id == previous_run,
                        PlanningResult.product_id == product.id,
                        PlanningResult.warehouse_id == warehouse.id,
                    )
                ).first()
                if previous_run is not None
                else None
            )
            row = _store_pair(db, ctx, run_id, product, warehouse, previous)
            input_hashes.append(row.inputs_hash)
            result_hashes.append(row.result_hash)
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
        # Requests made before the run started are served by it.
        db.execute(
            update(RecalcRequest)
            .where(RecalcRequest.done_at.is_(None), RecalcRequest.requested_at <= started)
            .values(done_at=utc_now())
        )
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
    if db.scalar(select(RecalcRequest.id).where(RecalcRequest.done_at.is_(None)).limit(1)):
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


def current_results(db: Session) -> list[PlanningResult]:
    """Each pair's latest result: the latest full run, overlaid by immediate recalculations of
    single pairs made after it (D-41)."""
    full = latest(db)
    if full is None:
        return []
    found = {(r.product_id, r.warehouse_id): r for r in results(db, full.id)}
    for row in db.scalars(
        select(PlanningResult)
        .join(PlanningRun, PlanningRun.id == PlanningResult.run_id)
        .where(PlanningRun.trigger == "immediate", PlanningRun.id > full.id)
        .order_by(PlanningResult.id)
    ):
        found[(row.product_id, row.warehouse_id)] = row
    return list(found.values())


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
    previous = next(
        (
            r
            for r in current_results(db)
            if (r.product_id, r.warehouse_id) == (product.id, warehouse.id)
        ),
        None,
    )
    run = PlanningRun(
        trigger="immediate",
        as_of=ctx.as_of,
        first_week=ctx.first_week,
        algorithm=pipeline.ALGORITHM,
        started_at=started,
        status="running",
        data_time=ctx.data_time,
        stale=ctx.stale,
        settings={**pipeline._plain(ctx.settings), "_last_version": _settings_version(db) or 0},
        rules={code: {"value": s.value, "status": s.status} for code, s in ctx.rules.items()},
        pairs=1,
    )
    db.add(run)
    db.flush()
    row = _store_pair(db, ctx, run.id, product, warehouse, previous)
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
