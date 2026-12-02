"""Factories, calendars, ports and routes screen (WP6 slice 1; SUP-03, D-62, D-68):
``supply_planner.admin``.

The rules of the WP5 reference screen hold: every form validated on the server with unknown
fields refused, trimmed text, the CSRF token on every write, journal, a creation answered with a
redirect. Manufacturers, ports, factories and warehouses named by a form must exist; the
warehouse is read through the catalog's interface (D-06).
"""

from datetime import date
from typing import Annotated, Final

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import Field, StringConstraints
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN
from app.core.origin import ORIGINS
from app.modules.supply_planner import LOGISTICS_PATH
from app.modules.supply_planner.models import FactoryVersion, RouteVersion
from app.modules.supply_planner.services import logistics as service
from app.modules.supply_planner.services import recalc
from app.modules.supply_planner.services import reference as reference_service
from app.modules.supply_planner.web.reference import (
    EntityId,
    _OriginFields,
    amount,
    business_today,
    notice_of,
    origin_of,
    render,
)

NOTICES: Final = {
    "factory_added": "supply_planner.ui.factory_added",
    "port_added": "supply_planner.ui.port_added",
    "route_added": "supply_planner.ui.route_added",
}
WEEKDAYS: Final = tuple(range(1, 8))

router = APIRouter(prefix="/supply-planner/admin")

PlannerAdmin = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_ADMIN))]

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=128)]
# An amount of pieces: up to 12 digits and 6 places, point or comma; empty — not set.
OptionalAmount = Annotated[str, Field(max_length=20, pattern=r"^(|\d{1,12}([.,]\d{1,6})?)$")]
# Days of a stage: empty — no data (nothing is substituted, SUP-02).
StageDays = Annotated[str, Field(max_length=3, pattern=r"^(|\d{1,3})$")]
Weekday = Annotated[int, Field(ge=1, le=7)]
PositiveId = Annotated[int, Field(ge=1, le=2**63 - 1)]


class FactoryForm(_OriginFields):
    factory_id: EntityId = 0
    manufacturer_id: PositiveId
    name: Name
    default_moq: OptionalAmount = ""
    default_multiple: OptionalAmount = ""
    active: bool = False


class CalendarForm(_OriginFields):
    factory_id: PositiveId
    weekdays: Annotated[list[Weekday], Field(default_factory=list, max_length=7)]


class ClosureForm(_OriginFields):
    factory_id: PositiveId
    start: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    end: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")]
    yearly: bool = False
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=128)] = ""


class ClosureRemoveForm(_OriginFields):
    factory_id: PositiveId
    position: Annotated[int, Field(ge=0, le=service.MAX_CLOSURES)]


class PortForm(_OriginFields):
    port_id: EntityId = 0
    name: Name
    code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=16)] = ""
    active: bool = False


class RouteForm(_OriginFields):
    route_id: EntityId = 0
    factory_id: PositiveId
    port_from_id: PositiveId
    port_to_id: PositiveId
    warehouse_id: PositiveId
    name: Name
    is_default: bool = False
    active: bool = False
    preparation_days: StageDays = ""
    production_days: StageDays = ""
    to_port_days: StageDays = ""
    sea_days: StageDays = ""
    port_customs_days: StageDays = ""
    to_warehouse_days: StageDays = ""
    receiving_days: StageDays = ""


def page(
    request: Request,
    db: Session,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    factories = service.current_factories(db)
    ports = service.current_ports(db)
    warehouses = catalog_read.warehouses(db)
    calendars = service.current_calendars(db)
    return render(
        request,
        "planner_logistics.html",
        status_code,
        db=db,
        manufacturers=reference_service.current_manufacturers(db),
        factories=factories,
        factory_names={f.factory_id: f.name for f in factories},
        calendars=calendars,
        closures={k: service.calendar_closures(v) for k, v in calendars.items()},
        ports=ports,
        port_names={p.port_id: p.name for p in ports},
        routes=service.current_routes(db),
        warehouses=warehouses,
        warehouse_names={w.id: w.name for w in warehouses},
        stages=service.STAGES,
        weekdays=WEEKDAYS,
        pending=recalc.pending(db),
        factory_history=service.history(db, FactoryVersion),
        route_history=service.history(db, RouteVersion),
        origins=ORIGINS,
        today=business_today().isoformat(),
        error=error,
        notice=notice,
    )


def invalid(request: Request, db: Session, exc: service.InvalidValue) -> Response:
    return page(request, db, 422, error=f"supply_planner.ui.invalid.{exc.args[0]}")


@router.get("/logistics")
def logistics(request: Request, db: DB, auth: PlannerAdmin, notice: str | None = None) -> Response:
    return page(request, db, notice=NOTICES.get(notice or ""))


@router.post("/factories")
def save_factory(
    request: Request, db: DB, _w: Write, auth: PlannerAdmin, data: Annotated[FactoryForm, Form()]
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    try:
        outcome, _ = service.save_factory(
            db,
            auth.actor(request),
            data.factory_id or None,
            service.FactoryValues(
                data.manufacturer_id,
                data.name,
                amount(data.default_moq) if data.default_moq else None,
                amount(data.default_multiple) if data.default_multiple else None,
                data.active,
            ),
            origin,
            data.reason,
        )
    except service.InvalidValue as exc:
        return invalid(request, db, exc)
    if outcome == "missing":
        return page(request, db, 404, error="supply_planner.ui.not_found")
    if data.factory_id == 0:
        return RedirectResponse(f"{LOGISTICS_PATH}?notice=factory_added", status_code=303)
    return page(request, db, notice=notice_of(outcome))


def _save_calendar(
    request: Request,
    db: Session,
    auth: AuthContext,
    data: _OriginFields,
    factory_id: int,
    weekdays: list[int],
    closures: list[service.ClosureValues],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    try:
        outcome = service.save_calendar(
            db, auth.actor(request), factory_id, weekdays, closures, origin, data.reason
        )
    except service.InvalidValue as exc:
        return invalid(request, db, exc)
    if outcome == "missing":
        return page(request, db, 404, error="supply_planner.ui.not_found")
    return page(request, db, notice=notice_of(outcome))


@router.post("/factories/calendar")
def save_calendar(
    request: Request, db: DB, _w: Write, auth: PlannerAdmin, data: Annotated[CalendarForm, Form()]
) -> Response:
    current = service.current_calendars(db).get(data.factory_id)
    return _save_calendar(
        request,
        db,
        auth,
        data,
        data.factory_id,
        data.weekdays,
        service.calendar_closures(current),
    )


@router.post("/factories/calendar/closures")
def add_closure(
    request: Request, db: DB, _w: Write, auth: PlannerAdmin, data: Annotated[ClosureForm, Form()]
) -> Response:
    current = service.current_calendars(db).get(data.factory_id)
    if current is None:
        # Closures without working weekdays would make a calendar out of nothing (D-61).
        return page(request, db, 422, error="supply_planner.ui.invalid.weekdays_first")
    try:
        start, end = date.fromisoformat(data.start), date.fromisoformat(data.end)
    except ValueError:
        return page(request, db, 422, error="supply_planner.ui.invalid.closure_order")
    closures = [
        *service.calendar_closures(current),
        service.ClosureValues(start, end, data.yearly, data.note or None),
    ]
    return _save_calendar(
        request, db, auth, data, data.factory_id, list(current.weekdays), closures
    )


@router.post("/factories/calendar/closures/remove")
def remove_closure(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
    data: Annotated[ClosureRemoveForm, Form()],
) -> Response:
    current = service.current_calendars(db).get(data.factory_id)
    closures = service.calendar_closures(current)
    if current is None or data.position >= len(closures):
        return page(request, db, 404, error="supply_planner.ui.not_found")
    del closures[data.position]
    return _save_calendar(
        request, db, auth, data, data.factory_id, list(current.weekdays), closures
    )


@router.post("/ports")
def save_port(
    request: Request, db: DB, _w: Write, auth: PlannerAdmin, data: Annotated[PortForm, Form()]
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    outcome, _ = service.save_port(
        db,
        auth.actor(request),
        data.port_id or None,
        service.PortValues(data.name, data.code or None, data.active),
        origin,
        data.reason,
    )
    if outcome == "missing":
        return page(request, db, 404, error="supply_planner.ui.not_found")
    if data.port_id == 0:
        return RedirectResponse(f"{LOGISTICS_PATH}?notice=port_added", status_code=303)
    return page(request, db, notice=notice_of(outcome))


@router.post("/routes")
def save_route(
    request: Request, db: DB, _w: Write, auth: PlannerAdmin, data: Annotated[RouteForm, Form()]
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    stages = tuple(
        int(value) if (value := getattr(data, name)) else None for name in service.STAGES
    )
    try:
        outcome, _ = service.save_route(
            db,
            auth.actor(request),
            data.route_id or None,
            service.RouteValues(
                data.factory_id,
                data.port_from_id,
                data.port_to_id,
                data.warehouse_id,
                data.name,
                data.is_default,
                data.active,
                stages,
            ),
            origin,
            data.reason,
        )
    except service.InvalidValue as exc:
        return invalid(request, db, exc)
    if outcome == "missing":
        return page(request, db, 404, error="supply_planner.ui.not_found")
    if data.route_id == 0:
        return RedirectResponse(f"{LOGISTICS_PATH}?notice=route_added", status_code=303)
    return page(request, db, notice=notice_of(outcome))
