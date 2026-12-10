"""Product parameters screens (WP6 slice 2; SUP-02, D-62): ``supply_planner.admin``; the purchase
price also needs ``supply_planner.financials`` to be shown or changed (SECURITY_BASELINE §5, D-51).

The rules of the reference screens hold: forms validated on the server with unknown fields
refused, the CSRF token on every write, journal. The workbook of product bindings is checked by
the platform (``check_xlsx_upload``) before openpyxl reads it; the body limit of 1 MB applies.
"""

from datetime import date
from typing import Annotated, Final

from fastapi import APIRouter, Depends, File, Form, Path, Request, UploadFile
from fastapi.responses import Response
from pydantic import Field, StringConstraints, ValidationError
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN, SUPPLY_PLANNER_FINANCIALS
from app.core.errors import AppError
from app.core.files import MAX_UPLOAD_BYTES
from app.core.origin import ORIGINS
from app.modules.supply_planner.models import FactoryVersion
from app.modules.supply_planner.services import logistics, recalc
from app.modules.supply_planner.services import sku as service
from app.modules.supply_planner.services.versioning import current_version
from app.modules.supply_planner.web.rates import FinancialAdmin
from app.modules.supply_planner.web.reference import (
    _OriginFields,
    business_today,
    form_of,
    notice_of,
    only_fields,
    origin_of,
    render,
)

MONTHS: Final = tuple(range(1, 13))
router = APIRouter(prefix="/supply-planner/admin")

PlannerAdmin = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_ADMIN))]
ProductId = Annotated[int, Path(ge=1, le=2**63 - 1)]
WarehouseId = Annotated[int, Path(ge=1, le=2**63 - 1)]
# A number typed with a point or a comma; empty — not set (no data).
# Never more digits than the column keeps (SECURITY_BASELINE §8): refused by the form with 422,
# not failed by the database.
Number = Annotated[str, Field(max_length=24, pattern=r"^(|-?\d{1,12}([.,]\d{1,6})?)$")]  # 18,6
Volume = Annotated[str, Field(max_length=16, pattern=r"^(|\d{1,6}([.,]\d{1,6})?)$")]  # 12,6
Mass = Annotated[str, Field(max_length=16, pattern=r"^(|\d{1,9}([.,]\d{1,3})?)$")]  # 12,3
Coefficient = Annotated[str, Field(max_length=12, pattern=r"^(|\d{1,4}([.,]\d{1,4})?)$")]  # 8,4
Growth = Annotated[str, Field(max_length=12, pattern=r"^(|-?\d{1,5}([.,]\d{1,3})?)$")]  # 8,3
Weight = Annotated[str, Field(max_length=8, pattern=r"^(|\d([.,]\d{1,4})?)$")]  # 5,4
OptionalId = Annotated[int, Field(ge=0, le=2**63 - 1)]  # 0 — not set


class SkuForm(_OriginFields):
    factory_id: OptionalId = 0
    moq: Number = ""
    order_multiple: Number = ""
    pack_volume_m3: Volume = ""
    pack_weight_kg: Mass = ""
    analog_product_id: OptionalId = 0
    analog_coefficient: Coefficient = ""
    lifecycle: Annotated[str, Field(pattern=r"^(active|new|phase_out)$")] = "active"


class PriceForm(_OriginFields):
    purchase_price: Number = ""
    currency: Annotated[str, StringConstraints(strip_whitespace=True, max_length=3)] = ""


class WarehouseForm(_OriginFields):
    sales_start: Annotated[str, Field(pattern=r"^(|\d{4}-\d{2}-\d{2})$")] = ""
    reserve_kind: Annotated[str, Field(pattern=r"^(|units|weeks)$")] = ""
    reserve_value: Number = ""
    growth_pct: Growth = ""
    blend_weight: Weight = ""
    s1: Number = ""
    s2: Number = ""
    s3: Number = ""
    s4: Number = ""
    s5: Number = ""
    s6: Number = ""
    s7: Number = ""
    s8: Number = ""
    s9: Number = ""
    s10: Number = ""
    s11: Number = ""
    s12: Number = ""


class GroupForm(_OriginFields):
    group_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    warehouse_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    growth_pct: Growth = ""
    s1: Number = ""
    s2: Number = ""
    s3: Number = ""
    s4: Number = ""
    s5: Number = ""
    s6: Number = ""
    s7: Number = ""
    s8: Number = ""
    s9: Number = ""
    s10: Number = ""
    s11: Number = ""
    s12: Number = ""


class ImportForm(_OriginFields):
    pass


def list_page(
    request: Request,
    db: Session,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
    result: service.ImportResult | None = None,
) -> Response:
    factories = logistics.current_factories(db)
    return render(
        request,
        "planner_skus.html",
        status_code,
        db=db,
        products=service.module_products(db),
        params=service.current_all(db),
        effective=service.effective_all(db),
        factory_names={f.factory_id: f.name for f in factories},
        groups=[
            g
            for g in catalog_read.product_groups(db)
            if g.external_id in {p.group_external_id for p in service.module_products(db)}
        ],
        warehouses=service.planning_warehouses(db),
        months=MONTHS,
        pending=recalc.pending(db),
        origins=ORIGINS,
        today=business_today().isoformat(),
        result=result,
        error=error,
        notice=notice,
    )


def product_page(
    request: Request,
    db: Session,
    auth: AuthContext,
    product_id: int,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    products = service.module_products(db)
    product = next((p for p in products if p.id == product_id), None)
    if product is None:
        return list_page(request, db, 404, error="supply_planner.ui.not_found")
    row = service.current(db, product_id)
    found = service.effective_of(db, product_id)
    factory = (
        current_version(db, FactoryVersion, "factory_id", found.factory_id)
        if found.factory_id is not None
        else None
    )
    return render(
        request,
        "planner_sku.html",
        status_code,
        db=db,
        product=product,
        row=row,
        rule=service.order_rule(row, factory),
        effective=found,
        effective_factory=factory,
        default_reserve=service.current_default_reserve(db),
        factories=logistics.current_factories(db),
        analogs=[p for p in products if p.id != product_id],
        warehouses=service.planning_warehouses(db),
        in_warehouses=service.current_in_warehouses(db, product_id),
        history=service.history(db, product_id),
        financials=auth.has(SUPPLY_PLANNER_FINANCIALS),
        lifecycles=service.LIFECYCLES,
        months=MONTHS,
        origins=ORIGINS,
        today=business_today().isoformat(),
        error=error,
        notice=notice,
    )


@router.get("/skus")
def skus(request: Request, db: DB, auth: PlannerAdmin) -> Response:
    return list_page(request, db)


@router.get("/skus/{product_id}")
def sku_card(request: Request, db: DB, auth: PlannerAdmin, product_id: ProductId) -> Response:
    return product_page(request, db, auth, product_id)


def _invalid(
    request: Request, db: Session, auth: AuthContext, product_id: int, name: str
) -> Response:
    return product_page(
        request, db, auth, product_id, 422, error=f"supply_planner.ui.invalid.{name}"
    )


@router.post("/skus/group")
def apply_to_group(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
    data: Annotated[GroupForm, Form()],
) -> Response:
    """Growth and seasonality of a product group in a warehouse (D-13), per product."""
    origin = origin_of(data)
    if origin is None:
        return list_page(request, db, 422, error="supply_planner.ui.source_required")
    try:
        months = [service.parse_decimal(getattr(data, f"s{m}")) for m in MONTHS]
        if all(m is None for m in months):
            seasonality = None
        elif any(m is None for m in months):
            raise service.InvalidValue("seasonality")
        else:
            seasonality = tuple(m for m in months if m is not None)
        saved, unchanged = service.apply_to_group(
            db,
            auth.actor(request),
            data.group_id,
            data.warehouse_id,
            service.parse_decimal(data.growth_pct),
            seasonality,
            origin,
            data.reason,
        )
    except service.InvalidValue as exc:
        return list_page(request, db, 422, error=f"supply_planner.ui.invalid.{exc.args[0]}")
    if saved + unchanged == 0:
        return list_page(request, db, 404, error="supply_planner.ui.not_found")
    return list_page(request, db, notice="supply_planner.ui.group_applied")


# Before the routes with a product id: "import" is not an id.
@router.post("/skus/import")
def import_bindings(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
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
    """The workbook comes with the form's other fields: they are checked by the same rules as
    every form of the module (``ImportForm``) — only the file is apart."""
    try:
        data = ImportForm(
            origin=origin_kind, reason=reason, confirmed_by=confirmed_by, confirmed_on=confirmed_on
        )
    except ValidationError:
        return list_page(request, db, 422, error="supply_planner.ui.invalid.form")
    origin = origin_of(data)
    if origin is None:
        return list_page(request, db, 422, error="supply_planner.ui.source_required")
    content = workbook.file.read(MAX_UPLOAD_BYTES + 1)
    try:
        rows = service.read_bindings(workbook.filename or "", content)
    except AppError:
        return list_page(request, db, 422, error="supply_planner.ui.invalid.workbook")
    except service.InvalidValue as exc:
        return list_page(request, db, 422, error=f"supply_planner.ui.invalid.{exc.args[0]}")
    except Exception:  # openpyxl on a damaged workbook: the user sees one plain message
        return list_page(request, db, 422, error="supply_planner.ui.invalid.workbook")
    result = service.import_bindings(db, auth.actor(request), rows, origin, data.reason)
    if result.errors:
        return list_page(request, db, 422, error="supply_planner.ui.import_refused", result=result)
    return list_page(request, db, notice="supply_planner.ui.import_done", result=result)


@router.post("/skus/{product_id}")
def save_sku(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
    product_id: ProductId,
    data: Annotated[SkuForm, Form()],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return product_page(
            request, db, auth, product_id, 422, error="supply_planner.ui.source_required"
        )
    try:
        values = service.SkuValues(
            data.factory_id or None,
            service.parse_decimal(data.moq),
            service.parse_decimal(data.order_multiple),
            service.parse_decimal(data.pack_volume_m3),
            service.parse_decimal(data.pack_weight_kg),
            data.analog_product_id or None,
            service.parse_decimal(data.analog_coefficient),
            data.lifecycle,
        )
        outcome = service.save(db, auth.actor(request), product_id, values, origin, data.reason)
    except service.InvalidValue as exc:
        return _invalid(request, db, auth, product_id, exc.args[0])
    if outcome == "missing":
        return list_page(request, db, 404, error="supply_planner.ui.not_found")
    return product_page(request, db, auth, product_id, notice=notice_of(outcome))


@router.post("/skus/{product_id}/price")
def save_price(
    request: Request,
    db: DB,
    auth: FinancialAdmin,
    _w: Write,
    product_id: ProductId,
    data: Annotated[PriceForm, Depends(form_of(PriceForm))],
) -> Response:
    # One access rule per route (S01): financials; the price is a parameter of the module's
    # administration, so the administrator's permission is required as well (FinancialAdmin).
    origin = origin_of(data)
    if origin is None:
        return product_page(
            request, db, auth, product_id, 422, error="supply_planner.ui.source_required"
        )
    try:
        outcome = service.save_price(
            db,
            auth.actor(request),
            product_id,
            service.parse_decimal(data.purchase_price),
            data.currency.upper() or None,
            origin,
            data.reason,
        )
    except service.InvalidValue as exc:
        return _invalid(request, db, auth, product_id, exc.args[0])
    if outcome == "missing":
        return list_page(request, db, 404, error="supply_planner.ui.not_found")
    return product_page(request, db, auth, product_id, notice=notice_of(outcome))


@router.post("/skus/{product_id}/warehouses/{warehouse_id}")
def save_in_warehouse(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
    product_id: ProductId,
    warehouse_id: WarehouseId,
    data: Annotated[WarehouseForm, Form()],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return product_page(
            request, db, auth, product_id, 422, error="supply_planner.ui.source_required"
        )
    try:
        months = [service.parse_decimal(getattr(data, f"s{m}")) for m in MONTHS]
        if all(m is None for m in months):
            seasonality = None
        elif any(m is None for m in months):
            raise service.InvalidValue("seasonality")
        else:
            seasonality = tuple(m for m in months if m is not None)
        values = service.WarehouseValues(
            date.fromisoformat(data.sales_start) if data.sales_start else None,
            data.reserve_kind or None,
            service.parse_decimal(data.reserve_value),
            service.parse_decimal(data.growth_pct),
            seasonality,
            service.parse_decimal(data.blend_weight),
        )
        outcome = service.save_in_warehouse(
            db, auth.actor(request), product_id, warehouse_id, values, origin, data.reason
        )
    except ValueError as exc:
        name = exc.args[0] if isinstance(exc, service.InvalidValue) else "sales_start"
        return _invalid(request, db, auth, product_id, name)
    if outcome == "missing":
        return product_page(request, db, auth, product_id, 404, error="supply_planner.ui.not_found")
    return product_page(request, db, auth, product_id, notice=notice_of(outcome))
