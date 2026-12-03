"""Orders and Containers screens (WP7 slice 6; ORD-01…ORD-08, O04, O06, O07, O09, O10).

``supply_planner.view`` opens the list and an order; ``supply_planner.edit`` builds drafts and
changes them — lines, container type, containers, the overflow, ETA, status, PO links, a
suggestion applied; ``supply_planner.approve`` approves (without it — 403, journalled by the
permission check, O09); money only with ``supply_planner.financials`` (D-51, D-68).

Every form carries a one-time token (``services.submission``) and the number of the version the
user saw: a form sent twice changes nothing the second time, and a change made meanwhile by
someone else refuses the older form instead of overwriting it. A change of an incoming order —
approved, ordered, shipped — recalculates its products at once (D-41, O06).
"""

from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Path, Query, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import Field
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit import journal
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import (
    SUPPLY_PLANNER_APPROVE,
    SUPPLY_PLANNER_EDIT,
    SUPPLY_PLANNER_FINANCIALS,
    SUPPLY_PLANNER_VIEW,
)
from app.core.errors import request_language
from app.core.web.forms import FormModel, TrimmedReason
from app.integrations.erply import read as erply_read
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.services import (
    approval,
    composition,
    drafts,
    logistics,
    order_cost,
    order_export,
    order_origin,
    orders,
    reference,
    sku,
    submission,
    variants,
)
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.services.versioning import MODULE
from app.modules.supply_planner.web.planning import navigation
from app.modules.supply_planner.web.reference import business_today, render

ORDERS_PATH: Final = "/supply-planner/orders"
PAGE_SIZE: Final = 100
XLSX: Final = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STATUS_ACTIONS: Final = {
    domain.DRAFT: "reopen",
    domain.ORDERED: "order",
    domain.SHIPPED: "ship",
    domain.RECEIVED: "receive",
    domain.CANCELLED: "cancel",
}

router = APIRouter(prefix=ORDERS_PATH)

Viewer = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_VIEW))]
Planner = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_EDIT))]
Approver = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_APPROVE))]
Id = Annotated[int, Path(ge=1, le=2**63 - 1)]
Ref = Annotated[int, Field(ge=1, le=2**63 - 1)]
Token = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{20,64}$")]
Quantity = Annotated[str, Field(max_length=24, pattern=r"^\d{1,12}([.,]\d{1,6})?$")]
Day = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]


class _Form(FormModel):
    submission: Token
    version: Ref
    reason: TrimmedReason


class BuildForm(FormModel):
    submission: Token
    reason: TrimmedReason


class LineForm(_Form):
    product_id: Ref
    quantity: Quantity


class AddLineForm(_Form):
    code: Annotated[str, Field(min_length=1, max_length=64)]
    quantity: Quantity


class ProductForm(_Form):
    product_id: Ref


class ContainerForm(_Form):
    container_type_id: Ref


class StatusForm(_Form):
    status: Annotated[str, Field(pattern=r"^(draft|ordered|shipped|received|cancelled)$")]


class EtaForm(_Form):
    eta: Day


class ContainerEtaForm(_Form):
    position: Annotated[int, Field(ge=1, le=500)]
    eta: Annotated[str, Field(pattern=r"^(|\d{4}-\d{2}-\d{2})$")] = ""  # empty — the order's


class LinkForm(_Form):
    product_id: Ref
    document_id: Annotated[int, Field(ge=0, le=2**63 - 1)] = 0  # 0 — unlink
    stable_row_id: Annotated[int, Field(ge=0, le=2**63 - 1)] = 0


class PlainForm(_Form):
    pass


class ApproveForm(_Form):
    constraints_checked: bool = False  # the container type's constraints checked by the approver


class VariantForm(_Form):
    kind: Annotated[str, Field(pattern=r"^(recommended|top_up|postpone|container|route)$")]
    param: Annotated[int, Field(ge=0, le=2**63 - 1)] = 0  # 0 — none


def number(text: str) -> Decimal:
    try:
        return Decimal(text.replace(",", "."))
    except InvalidOperation:
        raise ValueError("number") from None


def _names(db: Session) -> dict[str, Any]:
    return {
        "factories": {f.factory_id: f.name for f in logistics.current_factories(db)},
        "warehouses": {w.id: w.name for w in catalog_read.warehouses(db)},
        "products": {p.id: p for p in sku.module_products(db)},
        "containers": {c.container_type_id: c for c in reference.current_container_types(db)},
        "routes": {r.route_id: r.name for r in logistics.current_routes(db)},
    }


def list_page(
    request: Request,
    db: Session,
    auth: AuthContext,
    status_code: int = 200,
    *,
    built: drafts.Built | None = None,
    error: str | None = None,
    page: int = 1,
) -> Response:
    rows, total = orders.orders_page(db, (page - 1) * PAGE_SIZE, PAGE_SIZE)
    return render(
        request,
        "sp_orders.html",
        status_code,
        db=db,
        nav=navigation(auth),
        orders=rows,
        page=page,
        pages=max(1, -(-total // PAGE_SIZE)),
        total=total,
        built=built,
        can_edit=auth.has(SUPPLY_PLANNER_EDIT),
        new_token=submission.new_token,
        error=error,
        **_names(db),
    )


@router.get("")
def orders_list(
    request: Request,
    db: DB,
    auth: Viewer,
    page: Annotated[int, Query(ge=1, le=100000)] = 1,
) -> Response:
    """The orders, a page of 100 at a time (SECURITY_BASELINE §7)."""
    return list_page(request, db, auth, page=page)


@router.post("/build")
def build(
    request: Request, db: DB, _w: Write, auth: Planner, data: Annotated[BuildForm, Form()]
) -> Response:
    """Drafts for every group of the current recommendations without an order (ORD-01)."""
    if not submission.claim(db, data.submission):
        return list_page(request, db, auth, error="supply_planner.ui.already_saved")
    built = drafts.build(db, auth.actor(request), data.reason)
    return list_page(request, db, auth, built=built)


def order_page(
    request: Request,
    db: Session,
    auth: AuthContext,
    order_id: int,
    status_code: int = 200,
    *,
    error: str | None = None,
    reasons: Any = None,
    notice: str | None = None,
) -> Response:
    order = orders.get(db, order_id)
    if order is None:
        return render(request, "sp_card_missing.html", 404, db=db, nav=navigation(auth))
    financials = auth.has(SUPPLY_PLANNER_FINANCIALS)
    today = business_today()
    candidates: dict[int, list[Any]] = {}
    products = {p.id: p for p in sku.module_products(db)}
    warehouse = next((w for w in catalog_read.warehouses(db) if w.id == order.warehouse_id), None)
    if order.state.status in domain.PO_LINKABLE and warehouse is not None:
        for line in order.state.lines:
            product = products.get(line.product)
            if product is None:
                continue
            rows = [
                r
                for r in erply_read.open_order_rows(db, product.external_id)
                if r.warehouse_external_id == warehouse.external_id
            ]
            # A hint, not a choice: the rows of the product in the warehouse, nearest quantity
            # first (ARCHITECTURE §10.2 p. 9).
            candidates[line.product] = sorted(
                rows, key=lambda r: (abs(r.amount - line.quantity), r.document_id)
            )[:5]
    return render(
        request,
        "sp_order.html",
        status_code,
        db=db,
        nav=navigation(auth),
        order=order,
        layout=composition.layout(db, order),
        cost=order_cost.cost(db, order) if financials else None,
        readiness=approval.readiness(db, order, today)
        if order.state.status == domain.DRAFT
        else None,
        deviations=drafts.deviations(db, order),
        origins=order_origin.origins(db, order),
        history=orders.history(db, order_id),
        candidates=candidates,
        financials=financials,
        can_edit=auth.has(SUPPLY_PLANNER_EDIT),
        can_approve=auth.has(SUPPLY_PLANNER_APPROVE),
        moves=sorted(domain.MOVES[order.state.status] - {domain.APPROVED}),
        constraints=approval.constraints_of(db, order.state.container_type),
        new_token=submission.new_token,
        error=error,
        reasons=reasons,
        notice=notice,
        **_names(db),
    )


@router.get("/{order_id}")
def order_view(request: Request, db: DB, auth: Viewer, order_id: Id) -> Response:
    return order_page(request, db, auth, order_id)


@router.get("/{order_id}/export.xlsx")
def export(request: Request, db: DB, auth: Viewer, order_id: Id) -> Response:
    """The approved order as XLSX for the PO typed into Erply by hand (ORD-07, O08); money and
    freight only with ``financials``. Journalled apart: a GET writes nothing of its own."""
    order = orders.get(db, order_id)
    if order is None:
        return render(request, "sp_card_missing.html", 404, db=db, nav=navigation(auth))
    financials = auth.has(SUPPLY_PLANNER_FINANCIALS)
    try:
        found = order_export.export(db, order, financials, request_language(request))
    except order_export.NotExportable:
        return order_page(
            request, db, auth, order_id, 409, error="supply_planner.ui.order.not_exportable"
        )
    journal.write_separately(
        request.app.state.sessions,
        auth.actor(request),
        module=MODULE,
        action="supply_planner.order_exported",
        outcome="success",
        object_type="supply_order",
        object_id=order.id,
        details={"number": order.number, "status": order.state.status, "financials": financials},
    )
    return Response(
        found.content,
        media_type=XLSX,
        headers={"Content-Disposition": f'attachment; filename="{found.filename}"'},
    )


def _recalculate(db: Session, order_id: int) -> None:
    """The products of an incoming order at once (D-41): approved, moved, linked, cancelled."""
    order = orders.get(db, order_id)
    if order is None:
        return
    warehouse = next((w for w in sku.planning_warehouses(db) if w.id == order.warehouse_id), None)
    products = {p.id: p for p in sku.module_products(db)}
    if warehouse is None:
        return
    for line in order.state.lines:
        product = products.get(line.product)
        if product is not None:
            planning_run.recalculate_pair(db, product, warehouse)


def _act(
    request: Request,
    db: Session,
    auth: AuthContext,
    order_id: int,
    data: _Form,
    change: Callable[[orders.Order], str],
    recalculate: bool = False,
) -> Response:
    """Run one change of the order: the token and the change share a savepoint, so a refused
    change gives the token back for the corrected form (review WP6)."""
    order = orders.get(db, order_id)
    if order is None:
        return order_page(request, db, auth, order_id)
    savepoint = db.begin_nested()
    if not submission.claim(db, data.submission):
        savepoint.rollback()
        return order_page(request, db, auth, order_id, notice="supply_planner.ui.already_saved")
    try:
        outcome = change(order)
    except approval.Blocked as exc:
        savepoint.rollback()
        return order_page(
            request,
            db,
            auth,
            order_id,
            422,
            error="supply_planner.ui.order.blocked",
            reasons=exc.readiness,
        )
    except ValueError as exc:
        savepoint.rollback()
        name = str(exc.args[0]) if exc.args else "form"
        return order_page(
            request, db, auth, order_id, 422, error=f"supply_planner.ui.order.invalid.{name}"
        )
    if outcome == "missing":
        savepoint.rollback()
        return order_page(request, db, auth, order_id, 404, error="supply_planner.ui.not_found")
    savepoint.commit()
    if outcome == "saved" and recalculate:
        _recalculate(db, order_id)
    return RedirectResponse(f"{ORDERS_PATH}/{order_id}", status_code=303)


def _with_lines(order: orders.Order, lines: tuple[domain.Line, ...]) -> domain.State:
    return domain.State(
        order.state.status,
        order.state.container_type,
        order.state.route,
        order.state.eta,
        lines,
        order.state.containers,
    )


@router.post("/{order_id}/lines")
def edit_line(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[LineForm, Form()],
) -> Response:
    """A line's quantity changed (Edit, O04)."""

    def change(order: orders.Order) -> str:
        quantity = number(data.quantity)
        if data.product_id not in {line.product for line in order.state.lines}:
            return "missing"
        lines = tuple(
            domain.Line(
                line.product,
                quantity,
                line.needed,
                line.recommended,
                line.unavoidable,
                line.result_id,
                line.po_line,
            )
            if line.product == data.product_id
            else line
            for line in order.state.lines
        )
        return orders.save(
            db,
            auth.actor(request),
            order_id,
            _with_lines(order, lines),
            "edit",
            data.reason,
            data.version,
        )

    return _act(request, db, auth, order_id, data, change)


@router.post("/{order_id}/lines/add")
def add_line(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[AddLineForm, Form()],
) -> Response:
    """A product added by its code (Add, O04): the module's product, not yet in the order."""

    def change(order: orders.Order) -> str:
        quantity = number(data.quantity)
        found = [p for p in sku.module_products(db) if (p.code or "") == data.code.strip()]
        if len(found) != 1:
            raise ValueError("product")
        lines = (*order.state.lines, domain.Line(found[0].id, quantity))
        return orders.save(
            db,
            auth.actor(request),
            order_id,
            _with_lines(order, lines),
            "edit",
            data.reason,
            data.version,
        )

    return _act(request, db, auth, order_id, data, change)


@router.post("/{order_id}/lines/remove")
def remove_line(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[ProductForm, Form()],
) -> Response:
    """A line removed — always with a reason (Remove, O04)."""

    def change(order: orders.Order) -> str:
        if data.product_id not in {line.product for line in order.state.lines}:
            return "missing"
        lines = tuple(line for line in order.state.lines if line.product != data.product_id)
        return orders.save(
            db,
            auth.actor(request),
            order_id,
            _with_lines(order, lines),
            "edit",
            data.reason,
            data.version,
        )

    return _act(request, db, auth, order_id, data, change)


@router.post("/{order_id}/container")
def change_container(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[ContainerForm, Form()],
) -> Response:
    """Another container type: the lines are laid again into as many as they need."""

    def change(order: orders.Order) -> str:
        state = domain.State(
            order.state.status,
            data.container_type_id,
            order.state.route,
            order.state.eta,
            order.state.lines,
            order.state.containers,
        )
        count = composition.needed(db, order.factory_id, state)
        state = domain.State(
            state.status, state.container_type, state.route, state.eta, state.lines, count
        )
        return orders.save(
            db, auth.actor(request), order_id, state, "edit", data.reason, data.version
        )

    return _act(request, db, auth, order_id, data, change)


@router.post("/{order_id}/containers/add")
def add_container(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[PlainForm, Form()],
) -> Response:
    return _act(
        request,
        db,
        auth,
        order_id,
        data,
        lambda order: composition.add_container(
            db, auth.actor(request), order_id, data.reason, data.version
        ),
    )


@router.post("/{order_id}/overflow/move")
def move_overflow(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[PlainForm, Form()],
) -> Response:
    return _act(
        request,
        db,
        auth,
        order_id,
        data,
        lambda order: composition.move_overflow(
            db, auth.actor(request), order_id, data.reason, data.version
        )[0],
    )


@router.post("/{order_id}/suggestion")
def apply_suggestion(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[ProductForm, Form()],
) -> Response:
    """The quantity the calculation recommends now, applied to a draft by an explicit action
    (ORD-05); an approved order is reopened first."""

    def change(order: orders.Order) -> str:
        if order.state.status != domain.DRAFT:
            raise ValueError("not_editable")
        found = next(
            (d for d in drafts.deviations(db, order) if d.product_id == data.product_id), None
        )
        if found is None:
            return "unchanged"
        replacement = None
        current = next((x for x in order.state.lines if x.product == data.product_id), None)
        if found.recommended_now > 0:
            replacement = domain.Line(
                data.product_id,
                found.recommended_now,
                current.needed if current else None,
                found.recommended_now,
                current.unavoidable if current else Decimal(0),
                current.result_id if current else None,
            )
        lines: tuple[domain.Line, ...] = tuple(
            x for x in order.state.lines if x.product != data.product_id
        )
        if replacement is not None:
            # In its place when it was there, at the end when it is new.
            position = next(
                (i for i, x in enumerate(order.state.lines) if x.product == data.product_id),
                len(lines),
            )
            lines = (*lines[:position], replacement, *lines[position:])
        return orders.save(
            db,
            auth.actor(request),
            order_id,
            _with_lines(order, lines),
            "edit",
            data.reason,
            data.version,
        )

    return _act(request, db, auth, order_id, data, change)


@router.post("/{order_id}/approve")
def approve(
    request: Request,
    db: DB,
    _w: Write,
    auth: Approver,
    order_id: Id,
    data: Annotated[ApproveForm, Form()],
) -> Response:
    """Approval with ``supply_planner.approve`` only; refused with every reason while anything
    blocks (O09, O10)."""
    return _act(
        request,
        db,
        auth,
        order_id,
        data,
        lambda order: approval.approve(
            db,
            auth.actor(request),
            order_id,
            data.reason,
            business_today(),
            data.version,
            data.constraints_checked,
        ),
        recalculate=True,
    )


@router.post("/{order_id}/approve-ready")
def approve_ready(
    request: Request,
    db: DB,
    _w: Write,
    auth: Approver,
    order_id: Id,
    data: Annotated[ApproveForm, Form()],
) -> Response:
    """The blocked lines to a separate draft, the rest approved — one action (D-61)."""
    return _act(
        request,
        db,
        auth,
        order_id,
        data,
        lambda order: approval.approve_ready(
            db,
            auth.actor(request),
            order_id,
            data.reason,
            business_today(),
            data.version,
            data.constraints_checked,
        )[0],
        recalculate=True,
    )


@router.post("/{order_id}/status")
def move_status(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[StatusForm, Form()],
) -> Response:
    """Reopen, ordered, shipped, received, cancelled (ORD-06); approving has its own form."""

    def change(order: orders.Order) -> str:
        state = domain.State(
            data.status,
            order.state.container_type,
            order.state.route,
            order.state.eta,
            order.state.lines,
            order.state.containers,
        )
        return orders.save(
            db,
            auth.actor(request),
            order_id,
            state,
            STATUS_ACTIONS[data.status],
            data.reason,
            data.version,
        )

    return _act(request, db, auth, order_id, data, change, recalculate=True)


@router.post("/{order_id}/eta")
def move_eta(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[EtaForm, Form()],
) -> Response:
    """A new ETA, kept in the history, recalculating the projection (ORD-06, O06, T19, T20)."""

    def change(order: orders.Order) -> str:
        state = domain.State(
            order.state.status,
            order.state.container_type,
            order.state.route,
            date.fromisoformat(data.eta),
            order.state.lines,
            order.state.containers,
        )
        return orders.save(
            db, auth.actor(request), order_id, state, "eta", data.reason, data.version
        )

    return _act(request, db, auth, order_id, data, change, recalculate=True)


@router.post("/{order_id}/containers/eta")
def move_container_eta(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[ContainerEtaForm, Form()],
) -> Response:
    """One container's ETA of an approved order (ORD-06, T20); its part recalculated at once."""
    return _act(
        request,
        db,
        auth,
        order_id,
        data,
        lambda order: orders.move_container(
            db,
            auth.actor(request),
            order_id,
            data.position,
            date.fromisoformat(data.eta) if data.eta else None,
            data.reason,
            data.version,
        ),
        recalculate=True,
    )


@router.post("/{order_id}/po-link")
def link_po(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[LinkForm, Form()],
) -> Response:
    """A line linked to a line of the Erply PO created by hand — then only the PO counts (D-17,
    O07); document 0 unlinks. The PO line must be a purchase order line of the same product and
    warehouse, not linked to another order line."""

    def change(order: orders.Order) -> str:
        if data.product_id not in {line.product for line in order.state.lines}:
            return "missing"
        ref = (data.document_id, data.stable_row_id) if data.document_id else None
        if ref is not None:
            _check_po_line(db, order, data.product_id, ref)
        lines = tuple(
            domain.Line(
                line.product,
                line.quantity,
                line.needed,
                line.recommended,
                line.unavoidable,
                line.result_id,
                ref,
            )
            if line.product == data.product_id
            else line
            for line in order.state.lines
        )
        return orders.save(
            db,
            auth.actor(request),
            order_id,
            _with_lines(order, lines),
            "po_link",
            data.reason,
            data.version,
        )

    return _act(request, db, auth, order_id, data, change, recalculate=True)


def _check_po_line(db: Session, order: orders.Order, product_id: int, ref: tuple[int, int]) -> None:
    product = next((p for p in sku.module_products(db) if p.id == product_id), None)
    warehouse = next((w for w in catalog_read.warehouses(db) if w.id == order.warehouse_id), None)
    if product is None or warehouse is None:
        raise ValueError("po_line")
    row = next(
        (
            r
            for r in erply_read.open_order_rows(db, product.external_id)
            if (r.document_id, r.stable_row_id) == ref
        ),
        None,
    )
    if row is None or row.warehouse_external_id != warehouse.external_id:
        raise ValueError("po_line")


@router.get("/{order_id}/variants")
def compare(request: Request, db: DB, auth: Viewer, order_id: Id) -> Response:
    """The variants of a draft side by side (ORD-09, O12): no single score, no automatic choice;
    money only with ``financials``."""
    order = orders.get(db, order_id)
    if order is None or order.state.status != domain.DRAFT:
        return render(request, "sp_card_missing.html", 404, db=db, nav=navigation(auth))
    return render(
        request,
        "sp_order_variants.html",
        db=db,
        nav=navigation(auth),
        order=order,
        variants=variants.variants(db, order),
        financials=auth.has(SUPPLY_PLANNER_FINANCIALS),
        can_edit=auth.has(SUPPLY_PLANNER_EDIT),
        new_token=submission.new_token,
        **_names(db),
    )


@router.post("/{order_id}/variants/apply")
def apply_variant(
    request: Request,
    db: DB,
    _w: Write,
    auth: Planner,
    order_id: Id,
    data: Annotated[VariantForm, Form()],
) -> Response:
    """The chosen variant, rebuilt on the server, as a new version of the draft (ORD-09)."""
    return _act(
        request,
        db,
        auth,
        order_id,
        data,
        lambda order: variants.apply(
            db,
            auth.actor(request),
            order_id,
            data.kind,
            data.param or None,
            data.reason,
            data.version,
        ),
    )
