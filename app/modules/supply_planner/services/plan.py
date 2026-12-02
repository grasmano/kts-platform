"""Manual plans (WP6 slice 5; SUP-06, B13, D-13, D-62): ``supply_planner.edit``.

A plan is versioned as a whole: each change — by a tool, by a range or by a workbook — is a new
version with origin class, reason, author and the tool's name, journalled, and queues the
recalculation of its pair. Quantities never go negative; weeks are Mondays.

The workbook: first sheet, a header row, then A — product code, B — warehouse name, C — any day of
the week (a date), D — quantity. Every row is checked before anything is saved; one bad row and
nothing is saved. Its weeks replace those weeks of the current plan; other weeks stay.
"""

import io
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Final

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.files import check_xlsx_upload
from app.core.origin import Origin
from app.modules.supply_planner.domain import plan as domain
from app.modules.supply_planner.domain.demand import week_of
from app.modules.supply_planner.models import ManualPlan, ManualPlanVersion
from app.modules.supply_planner.services import recalc, sku
from app.modules.supply_planner.services.versioning import Outcome, current_version, save_version

TOOLS: Final = ("even", "months", "analog", "history", "range", "start", "import", "clear")
MAX_WEEKS: Final = 520
MAX_QUANTITY: Final = Decimal("1000000000")
MAX_IMPORT_ROWS: Final = 20000

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.plan_saved": (
        "product_id",
        "warehouse_id",
        "tool",
        "weeks",
        "total",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.plans_imported": ("rows", "plans", "saved", "unchanged", "reason"),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


def _entity(db: Session, product_id: int, warehouse_id: int) -> ManualPlan | None:
    return db.scalars(
        select(ManualPlan).where(
            ManualPlan.product_id == product_id, ManualPlan.warehouse_id == warehouse_id
        )
    ).first()


def decode(weeks: Mapping[str, str]) -> domain.Plan:
    return {date.fromisoformat(k): Decimal(v) for k, v in weeks.items()}


def encode(plan: Mapping[date, Decimal]) -> dict[str, str]:
    """Zero weeks left out; ISO text keys in order; quantities without trailing zeros."""
    return {
        week.isoformat(): format(quantity.normalize(), "f")
        for week, quantity in sorted(plan.items())
        if quantity != 0
    }


def current(db: Session, product_id: int, warehouse_id: int) -> ManualPlanVersion | None:
    entity = _entity(db, product_id, warehouse_id)
    return (
        None
        if entity is None
        else current_version(db, ManualPlanVersion, "manual_plan_id", entity.id)
    )


def current_plan(db: Session, product_id: int, warehouse_id: int) -> domain.Plan:
    row = current(db, product_id, warehouse_id)
    return {} if row is None else decode(row.weeks)


def history(
    db: Session, product_id: int, warehouse_id: int, limit: int = 30
) -> list[ManualPlanVersion]:
    entity = _entity(db, product_id, warehouse_id)
    if entity is None:
        return []
    return list(
        db.scalars(
            select(ManualPlanVersion)
            .where(ManualPlanVersion.manual_plan_id == entity.id)
            .order_by(ManualPlanVersion.valid_from.desc(), ManualPlanVersion.id.desc())
            .limit(limit)
        ).all()
    )


def _check(plan: Mapping[date, Decimal]) -> None:
    if len(plan) > MAX_WEEKS:
        raise InvalidValue("too_many_weeks")
    for week, quantity in plan.items():
        if week.weekday():
            raise InvalidValue("week")
        if not quantity.is_finite() or quantity < 0 or quantity > MAX_QUANTITY:
            raise InvalidValue("quantity")


def known_pair(db: Session, product_id: int, warehouse_id: int) -> bool:
    return product_id in {p.id for p in sku.module_products(db)} and warehouse_id in {
        w.id for w in sku.planning_warehouses(db)
    }


def save_plan(
    db: Session,
    actor: Actor,
    product_id: int,
    warehouse_id: int,
    plan: Mapping[date, Decimal],
    tool: str,
    origin: Origin,
    reason: str,
) -> Outcome:
    if tool not in TOOLS:
        raise InvalidValue("tool")
    if not known_pair(db, product_id, warehouse_id):
        return "missing"
    _check(plan)
    weeks = encode(plan)
    entity = _entity(db, product_id, warehouse_id)
    if entity is None:
        entity = ManualPlan(product_id=product_id, warehouse_id=warehouse_id)
        db.add(entity)
        db.flush()
    previous = current_version(db, ManualPlanVersion, "manual_plan_id", entity.id)
    if previous is not None and previous.weeks == weeks and origin.same_as(previous):
        return "unchanged"  # the same plan by another tool is still the same plan
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=ManualPlan,
        version_model=ManualPlanVersion,
        link="manual_plan_id",
        entity_id=entity.id,
        values={"weeks": weeks, "tool": tool},
        origin=origin,
        reason=reason,
        action="supply_planner.plan_saved",
        object_type="manual_plan",
        details={
            "product_id": product_id,
            "warehouse_id": warehouse_id,
            "tool": tool,
            "weeks": len(weeks),
            "total": format(sum(plan.values(), Decimal(0)).normalize(), "f"),
        },
    )
    if outcome == "saved":
        row = sku.current(db, product_id)
        scope = (
            recalc.Scope.of_pairs([(row.factory_id, warehouse_id)])
            if row is not None and row.factory_id is not None
            else recalc.Scope.all()
        )
        recalc.request(db, actor, scope, "manual_plan")
    return outcome


# --- workbook ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class ImportResult:
    rows: int
    plans: int
    saved: int
    unchanged: int
    errors: tuple[tuple[int, str], ...]


def read_rows(name: str, data: bytes) -> list[tuple[int, str, str, Any, Any]]:
    """(row number, product code, warehouse name, day, quantity); checked by the platform before
    openpyxl reads it (WP2, D-55)."""
    check_xlsx_upload(name, data)
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    try:
        found: list[tuple[int, str, str, Any, Any]] = []
        for number, row in enumerate(
            book.worksheets[0].iter_rows(min_row=2, max_col=4, values_only=True), 2
        ):
            cells = (*row, None, None, None, None)[:4]
            if all(c is None or str(c).strip() == "" for c in cells):
                continue
            code = "" if cells[0] is None else str(cells[0]).strip()
            warehouse = "" if cells[1] is None else str(cells[1]).strip()
            found.append((number, code, warehouse, cells[2], cells[3]))
            if len(found) > MAX_IMPORT_ROWS:
                raise InvalidValue("too_many_rows")
        return found
    finally:
        book.close()


def _day(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _quantity(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        quantity = Decimal(str(value).strip().replace(",", "."))
    except InvalidOperation:
        return None
    if not quantity.is_finite() or quantity < 0 or quantity > MAX_QUANTITY:
        return None
    return quantity


def import_rows(
    db: Session,
    actor: Actor,
    rows: Sequence[tuple[int, str, str, Any, Any]],
    origin: Origin,
    reason: str,
) -> ImportResult:
    products: dict[str, list[int]] = {}
    for p in sku.module_products(db):
        if p.code:
            products.setdefault(p.code.strip(), []).append(p.id)
    warehouses: dict[str, list[int]] = {}
    for w in sku.planning_warehouses(db):
        warehouses.setdefault(w.name.strip().casefold(), []).append(w.id)
    errors: list[tuple[int, str]] = []
    wanted: dict[tuple[int, int], dict[date, Decimal]] = {}
    for number, code, warehouse, day_value, quantity_value in rows:
        product_ids = products.get(code, [])
        warehouse_ids = warehouses.get(warehouse.casefold(), [])
        day = _day(day_value)
        quantity = _quantity(quantity_value)
        if len(product_ids) != 1:
            errors.append((number, "unknown_product" if not product_ids else "ambiguous_product"))
        elif len(warehouse_ids) != 1:
            errors.append(
                (number, "unknown_warehouse" if not warehouse_ids else "ambiguous_warehouse")
            )
        elif day is None:
            errors.append((number, "bad_day"))
        elif quantity is None:
            errors.append((number, "bad_quantity"))
        else:
            weeks = wanted.setdefault((product_ids[0], warehouse_ids[0]), {})
            week = week_of(day)
            if week in weeks and weeks[week] != quantity:
                errors.append((number, "conflicting_rows"))
            weeks[week] = quantity
    if not rows:
        errors.append((0, "empty"))
    # Every merged plan is checked before the first is written: weeks of the file together with
    # the weeks already planned may pass the limit (review WP6) -- refused, nothing saved.
    merged_plans: dict[tuple[int, int], dict[date, Decimal]] = {}
    if not errors:
        for (product_id, warehouse_id), weeks in wanted.items():
            merged = {**current_plan(db, product_id, warehouse_id), **weeks}
            try:
                _check(merged)
            except InvalidValue as exc:
                errors.append((0, str(exc.args[0])))
            merged_plans[(product_id, warehouse_id)] = merged
    if errors:
        return ImportResult(len(rows), 0, 0, 0, tuple(errors))
    saved = unchanged = 0
    for (product_id, warehouse_id), merged in merged_plans.items():
        outcome = save_plan(db, actor, product_id, warehouse_id, merged, "import", origin, reason)
        saved += outcome == "saved"
        unchanged += outcome == "unchanged"
    journal.write(
        db,
        actor,
        module="supply_planner",
        action="supply_planner.plans_imported",
        object_type="manual_plan",
        object_id=None,
        details={
            "rows": len(rows),
            "plans": len(wanted),
            "saved": saved,
            "unchanged": unchanged,
            "reason": reason,
        },
    )
    return ImportResult(len(rows), len(wanted), saved, unchanged, ())
