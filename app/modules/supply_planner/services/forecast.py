"""Forecast overrides and the forecast of a product in a warehouse (WP6 slice 6; SUP-07, SUP-08,
D-13, D-41, D-62).

Overrides are set by planners (``supply_planner.edit``): a value, +/- units or +/- % for a range of
weeks, with reason and author, as versions; taking one back is a version with ``active`` off. The
immediate recalculation of the pair (D-41) is the caller's: the screen recalculates in the same
response (slice 13); here a recalculation request is queued as for every change (D-62).

``forecast_of`` gathers the inputs of ``domain.forecast``: the demand history, the manual plan,
the parameters of the product in the warehouse, the module's settings ``N`` and ``K``, the active
overrides in the order they were made.
"""

from collections.abc import Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core import settings_store
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.modules.supply_planner.domain import forecast as domain
from app.modules.supply_planner.models import ForecastOverride, ForecastOverrideVersion
from app.modules.supply_planner.services import demand, plan, recalc, sku
from app.modules.supply_planner.services.versioning import Outcome, current_version, save_version

MAX_AMOUNT: Final = Decimal("1000000000")
HORIZON: Final = 104

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.override_saved": (
        "product_id",
        "warehouse_id",
        "first_week",
        "last_week",
        "kind",
        "amount",
        "active",
        "origin",
        "reason",
        "created",
    ),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


def current_overrides(
    db: Session, product_id: int, warehouse_id: int
) -> list[ForecastOverrideVersion]:
    """Every current override of the pair, active or not, in the order they were first made."""
    return list(
        db.scalars(
            select(ForecastOverrideVersion)
            .where(
                ForecastOverrideVersion.valid_to.is_(None),
                ForecastOverrideVersion.product_id == product_id,
                ForecastOverrideVersion.warehouse_id == warehouse_id,
            )
            .order_by(ForecastOverrideVersion.override_id)
        ).all()
    )


def save_override(
    db: Session,
    actor: Actor,
    override_id: int | None,
    product_id: int,
    warehouse_id: int,
    first_week: date,
    last_week: date,
    kind: str,
    amount: Decimal,
    active: bool,
    origin: Origin,
    reason: str,
) -> Outcome:
    if first_week.weekday() or last_week.weekday() or last_week < first_week:
        raise InvalidValue("weeks")
    if (last_week - first_week).days > 7 * HORIZON * 2:
        raise InvalidValue("weeks")
    if kind not in {k.value for k in domain.OverrideKind}:
        raise InvalidValue("kind")
    if not amount.is_finite() or abs(amount) > MAX_AMOUNT:
        raise InvalidValue("amount")
    if kind == domain.OverrideKind.VALUE and amount < 0:
        raise InvalidValue("amount")
    if kind == domain.OverrideKind.PERCENT and amount < -100:
        raise InvalidValue("amount")
    if not plan.known_pair(db, product_id, warehouse_id):
        return "missing"
    if override_id is not None:
        before = current_version(db, ForecastOverrideVersion, "override_id", override_id)
        if before is None or (before.product_id, before.warehouse_id) != (product_id, warehouse_id):
            return "missing"
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=ForecastOverride,
        version_model=ForecastOverrideVersion,
        link="override_id",
        entity_id=override_id,
        values={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "first_week": first_week,
            "last_week": last_week,
            "kind": kind,
            "amount": amount,
            "active": active,
        },
        origin=origin,
        reason=reason,
        action="supply_planner.override_saved",
        object_type="override",
        details={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "first_week": first_week.isoformat(),
            "last_week": last_week.isoformat(),
            "kind": kind,
            "amount": format(amount.normalize(), "f"),
            "active": active,
        },
    )
    if outcome == "saved":
        row = sku.current(db, product_id)
        scope = (
            recalc.Scope.of_pairs([(row.factory_id, warehouse_id)])
            if row is not None and row.factory_id is not None
            else recalc.Scope.all()
        )
        recalc.request(db, actor, scope, "override")
    return outcome


def forecast_of(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    first_week: date,
    weeks: int = HORIZON,
) -> domain.Forecast:
    """The forecast of the pair from ``first_week`` (a Monday) for ``weeks`` weeks."""
    return domain.forecast(inputs_of(db, product, warehouse, first_week, weeks))


def inputs_of(
    db: Session,
    product: catalog_read.ProductFacts,
    warehouse: catalog_read.WarehouseFacts,
    first_week: date,
    weeks: int = HORIZON,
    linked: Mapping[tuple[int, int], Decimal] | None = None,
) -> domain.Inputs:
    """Everything the forecast of the pair reads; ``linked`` as in ``demand.history``."""
    n = int(settings_store.current(db, "supply_planner.history_weeks"))
    k = int(settings_store.current(db, "supply_planner.blend_weeks"))
    params = sku.current_in_warehouses(db, product.id).get(warehouse.id)
    # Enough history for seasonality (104 available weeks) whatever N is.
    span = max(n, domain.HISTORY_WEEKS_FOR_SEASONALITY + 52)
    history = demand.history(
        db,
        product,
        warehouse,
        first_week - timedelta(weeks=span),
        first_week - timedelta(weeks=1),
        linked,
    )
    stored_plan = plan.current(db, product.id, warehouse.id)
    return domain.Inputs(
        history=history,
        plan=None if stored_plan is None else plan.decode(stored_plan.weeks),
        first_week=first_week,
        weeks=weeks,
        history_weeks=n,
        blend_weeks=k,
        sales_start=params.sales_start if params else None,
        manual_seasonality=(
            tuple(Decimal(c) for c in params.seasonality)
            if params is not None and params.seasonality is not None
            else None
        ),
        growth_pct=params.growth_pct if params else None,
        manual_w=params.blend_weight if params else None,
        overrides=[
            domain.Override(o.first_week, o.last_week, domain.OverrideKind(o.kind), o.amount)
            for o in current_overrides(db, product.id, warehouse.id)
            if o.active
        ],
    )
