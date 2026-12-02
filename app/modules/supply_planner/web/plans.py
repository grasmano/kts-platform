"""Manual plan screens (WP6 slice 5; SUP-06, B13, D-62): ``supply_planner.edit``.

Each tool is its own form and route; forms are validated on the server with unknown fields
refused and need the CSRF token; every change is a new version of the whole plan. The workbook is
checked by the platform before it is read; the body limit of 1 MB applies.
"""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Annotated, Final

from fastapi import APIRouter, Depends, File, Form, Path, Request, UploadFile
from fastapi.responses import Response
from pydantic import Field, ValidationError
from sqlalchemy.orm import Session

from app.core import settings_store
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import SUPPLY_PLANNER_EDIT
from app.core.errors import AppError
from app.core.files import MAX_UPLOAD_BYTES
from app.core.origin import ORIGINS, Origin
from app.core.web import pages
from app.modules.supply_planner.domain import plan as domain
from app.modules.supply_planner.domain.demand import week_of
from app.modules.supply_planner.services import demand, needs, plan, sku
from app.modules.supply_planner.web.reference import (
    _OriginFields,
    notice_of,
    only_fields,
    origin_of,
    render,
)

PLANS_PATH: Final = "/supply-planner/plans"
router = APIRouter(prefix=PLANS_PATH)

Planner = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_EDIT))]
Id = Annotated[int, Path(ge=1, le=2**63 - 1)]
Quantity = Annotated[str, Field(max_length=24, pattern=r"^\d{1,12}([.,]\d{1,6})?$")]
Share = Annotated[str, Field(max_length=12, pattern=r"^\d{1,3}([.,]\d{1,4})?$")]
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class EvenForm(_OriginFields):
    total: Quantity
    first_day: Day


class MonthsForm(_OriginFields):
    total: Quantity
    first_day: Day
    m1: Share
    m2: Share
    m3: Share
    m4: Share
    m5: Share
    m6: Share
    m7: Share
    m8: Share
    m9: Share
    m10: Share
    m11: Share
    m12: Share


class AnalogForm(_OriginFields):
    source_product_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    source: Annotated[str, Field(pattern=r"^(plan|history)$")]
    coefficient: Quantity
    shift_weeks: Annotated[int, Field(ge=-104, le=104)] = 0


class RangeForm(_OriginFields):
    first_day: Day
    last_day: Day
    quantity: Quantity


class StartForm(_OriginFields):
    start_day: Day


class ImportForm(_OriginFields):
    pass


def today() -> date:
    return datetime.now(pages.BUSINESS_TZ).date()


def number(text: str) -> Decimal:
    return Decimal(text.replace(",", "."))


def list_page(
    request: Request,
    db: Session,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
    result: plan.ImportResult | None = None,
) -> Response:
    products = sku.module_products(db)
    warehouses = sku.planning_warehouses(db)
    first = week_of(today())
    totals = {
        (p.id, w.id): sum(
            domain.within(plan.current_plan(db, p.id, w.id), first).values(), Decimal(0)
        )
        for p in products
        for w in warehouses
    }
    return render(
        request,
        "planner_plans.html",
        status_code,
        db=db,
        products=products,
        warehouses=warehouses,
        totals=totals,
        origins=ORIGINS,
        today=today().isoformat(),
        result=result,
        error=error,
        notice=notice,
    )


def plan_page(
    request: Request,
    db: Session,
    product_id: int,
    warehouse_id: int,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    products = sku.module_products(db)
    product = next((p for p in products if p.id == product_id), None)
    warehouse = next((w for w in sku.planning_warehouses(db) if w.id == warehouse_id), None)
    if product is None or warehouse is None:
        return list_page(request, db, 404, error="supply_planner.ui.not_found")
    first = week_of(today())
    weeks = domain.within(plan.current_plan(db, product_id, warehouse_id), first)
    return render(
        request,
        "planner_plan.html",
        status_code,
        db=db,
        product=product,
        warehouse=warehouse,
        weeks=list(weeks.items()),
        total=sum(weeks.values(), Decimal(0)),
        current=plan.current(db, product_id, warehouse_id),
        versions=plan.history(db, product_id, warehouse_id),
        analogs=[p for p in products if p.id != product_id],
        months=tuple(range(1, 13)),
        origins=ORIGINS,
        today=today().isoformat(),
        first_week=first.isoformat(),
        error=error,
        notice=notice,
    )


def _save(
    request: Request,
    db: Session,
    auth: AuthContext,
    product_id: int,
    warehouse_id: int,
    data: _OriginFields,
    build: Callable[[], domain.Plan],
    tool: str,
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return plan_page(
            request, db, product_id, warehouse_id, 422, error="supply_planner.ui.source_required"
        )
    try:
        outcome = plan.save_plan(
            db, auth.actor(request), product_id, warehouse_id, build(), tool, origin, data.reason
        )
    except (ValueError, plan.InvalidValue):
        return plan_page(
            request, db, product_id, warehouse_id, 422, error="supply_planner.ui.invalid.plan"
        )
    if outcome == "missing":
        return list_page(request, db, 404, error="supply_planner.ui.not_found")
    return plan_page(request, db, product_id, warehouse_id, notice=notice_of(outcome))


@router.get("")
def plans(request: Request, db: DB, auth: Planner) -> Response:
    return list_page(request, db)


@router.post("/import")
def import_plans(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    _fields: Annotated[
        None,
        Depends(only_fields("workbook", "origin", "reason", "confirmed_by", "confirmed_on")),
    ],
    workbook: Annotated[UploadFile, File()],
    origin_kind: Annotated[str, Form(alias="origin", max_length=16)],
    reason: Annotated[str, Form(max_length=256)],
    confirmed_by: Annotated[str, Form(max_length=128)] = "",
    confirmed_on: Annotated[str, Form(max_length=10)] = "",
) -> Response:
    try:
        data = ImportForm(
            origin=origin_kind, reason=reason, confirmed_by=confirmed_by, confirmed_on=confirmed_on
        )
    except ValidationError:
        return list_page(request, db, 422, error="supply_planner.ui.invalid.form")
    origin: Origin | None = origin_of(data)
    if origin is None:
        return list_page(request, db, 422, error="supply_planner.ui.source_required")
    content = workbook.file.read(MAX_UPLOAD_BYTES + 1)
    try:
        rows = plan.read_rows(workbook.filename or "", content)
    except AppError:
        return list_page(request, db, 422, error="supply_planner.ui.invalid.workbook")
    except plan.InvalidValue as exc:
        return list_page(request, db, 422, error=f"supply_planner.ui.invalid.{exc.args[0]}")
    except Exception:  # openpyxl on a damaged workbook: one plain message
        return list_page(request, db, 422, error="supply_planner.ui.invalid.workbook")
    result = plan.import_rows(db, auth.actor(request), rows, origin, data.reason)
    if result.errors:
        return list_page(request, db, 422, error="supply_planner.ui.import_refused", result=result)
    return list_page(request, db, notice="supply_planner.ui.plans_imported", result=result)


@router.get("/{product_id}/{warehouse_id}")
def plan_screen(
    request: Request, db: DB, auth: Planner, product_id: Id, warehouse_id: Id
) -> Response:
    return plan_page(request, db, product_id, warehouse_id)


@router.post("/{product_id}/{warehouse_id}/even")
def even(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[EvenForm, Form()],
) -> Response:
    def build() -> domain.Plan:
        first = week_of(date.fromisoformat(data.first_day))
        return domain.spread_even(number(data.total), first)

    return _save(request, db, auth, product_id, warehouse_id, data, build, "even")


@router.post("/{product_id}/{warehouse_id}/months")
def months(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[MonthsForm, Form()],
) -> Response:
    def build() -> domain.Plan:
        first = week_of(date.fromisoformat(data.first_day))
        # Shares are typed in % of the year.
        shares = [number(getattr(data, f"m{m}")) / 100 for m in range(1, 13)]
        return domain.spread_by_months(number(data.total), first, shares)

    return _save(request, db, auth, product_id, warehouse_id, data, build, "months")


@router.post("/{product_id}/{warehouse_id}/analog")
def analog(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[AnalogForm, Form()],
) -> Response:
    """B13: the analog's plan, or its regular demand of the last 52 weeks, times a coefficient."""

    def build() -> domain.Plan:
        products = {p.id: p for p in sku.module_products(db)}
        warehouses = {w.id: w for w in sku.planning_warehouses(db)}
        source = products.get(data.source_product_id)
        if source is None or source.id == product_id or warehouse_id not in warehouses:
            raise ValueError("analog")
        if data.source == "plan":
            profile = plan.current_plan(db, source.id, warehouse_id)
        else:
            last = week_of(today()) - timedelta(weeks=1)
            basis = str(settings_store.current(db, "supply_planner.stock_basis"))
            # Regular demand only, as in the working forecast: sales that belong to confirmed
            # needs are one-off (D-18, B13).
            linked = needs.one_off(db, source, warehouses[warehouse_id], basis, today())
            weeks = demand.history(
                db, source, warehouses[warehouse_id], last - timedelta(weeks=51), last, linked
            )
            profile = {w.week: w.regular for w in weeks}
        return domain.scaled(profile, number(data.coefficient), data.shift_weeks)

    tool = "analog" if data.source == "plan" else "history"
    return _save(request, db, auth, product_id, warehouse_id, data, build, tool)


@router.post("/{product_id}/{warehouse_id}/range")
def set_range(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[RangeForm, Form()],
) -> Response:
    def build() -> domain.Plan:
        return domain.set_range(
            plan.current_plan(db, product_id, warehouse_id),
            week_of(date.fromisoformat(data.first_day)),
            week_of(date.fromisoformat(data.last_day)),
            number(data.quantity),
        )

    return _save(request, db, auth, product_id, warehouse_id, data, build, "range")


@router.post("/{product_id}/{warehouse_id}/start")
def from_start(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    product_id: Id,
    warehouse_id: Id,
    data: Annotated[StartForm, Form()],
) -> Response:
    def build() -> domain.Plan:
        return domain.from_start(
            plan.current_plan(db, product_id, warehouse_id), date.fromisoformat(data.start_day)
        )

    return _save(request, db, auth, product_id, warehouse_id, data, build, "start")
