"""Manufacturers and container types screen (WP5, D-62, D-65, D-68): ``supply_planner.admin``.

Every form is validated on the server with unknown fields refused; text fields are trimmed before
their length is checked, brands and suppliers must exist in the catalog (read through its
interface, D-06). Every write needs the CSRF token and is journalled. A creation answers with a
redirect, so reloading the page does not create a second record.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import read as catalog_read
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN
from app.core.origin import ORIGINS, InvalidOrigin, Origin
from app.core.web import pages
from app.core.web.forms import ConfirmedBy, FormModel, IsoDate, OriginKind, TrimmedReason
from app.modules.supply_planner import REFERENCE_PATH as REFERENCE_PATH
from app.modules.supply_planner.services import reference as service
from app.modules.supply_planner.web.freshness import data_freshness

WEB_DIR: Final = Path(__file__).resolve().parent
NOTICES: Final = {
    "manufacturer_added": "supply_planner.ui.manufacturer_added",
    "container_type_added": "supply_planner.ui.container_type_added",
}

_shell_loader = pages.TEMPLATES.env.loader
assert _shell_loader is not None
_environment = Environment(
    loader=ChoiceLoader([FileSystemLoader(WEB_DIR / "templates"), _shell_loader]),
    autoescape=True,
)
_environment.filters.update(pages.TEMPLATES.env.filters)


def plain(value: object) -> object:
    """A stored quantity without its trailing zeros (100.000000 -> 100), never in exponent form;
    anything else as it is."""
    if isinstance(value, Decimal):
        text = format(value.normalize(), "f")
        return text
    return value


_environment.filters["plain"] = plain
TEMPLATES: Final = Jinja2Templates(env=_environment)

router = APIRouter(prefix="/supply-planner/admin")

PlannerAdmin = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_ADMIN))]

EntityId = Annotated[int, Field(ge=0, le=2**63 - 1)]
ExternalId = Annotated[int, Field(ge=1, le=2**63 - 1)]
# Decimal point or comma, as typed in either language; no more places than stored (a value is
# never rounded silently, ARCHITECTURE §5.3).
Volume = Annotated[str, Field(pattern=r"^\d{1,4}([.,]\d{1,3})?$")]
Weight = Annotated[str, Field(pattern=r"^\d{1,6}([.,]\d)?$")]


class _OriginFields(FormModel):
    origin: OriginKind
    confirmed_by: ConfirmedBy = ""
    confirmed_on: IsoDate = ""
    reason: TrimmedReason


class ManufacturerForm(_OriginFields):
    manufacturer_id: EntityId = 0  # 0: a new manufacturer
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=128)]
    in_module: bool = False
    brand_ids: Annotated[list[ExternalId], Field(default_factory=list, max_length=500)]
    supplier_ids: Annotated[list[ExternalId], Field(default_factory=list, max_length=500)]


class ContainerTypeForm(_OriginFields):
    container_type_id: EntityId = 0  # 0: a new container type
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=64)]
    volume_m3: Volume
    max_weight_kg: Weight
    constraints: Annotated[str, StringConstraints(strip_whitespace=True, max_length=256)] = ""
    active: bool = False


def _freshness(request: Request) -> list[Any]:
    """The data freshness every screen of the module shows (E03): read in a short session of
    its own, so no screen can forget it."""
    factory: sessionmaker[Session] | None = getattr(request.app.state, "sessions", None)
    if factory is None:
        return []
    with factory() as db:
        return data_freshness(request, db)


def render(
    request: Request,
    name: str,
    status_code: int = 200,
    *,
    db: Session | None = None,
    **extra: Any,
) -> Response:
    """A screen of the module, with the data freshness (E03) read in the request's own session
    ``db`` — no second connection from the pool (review WP6 verify)."""
    if "freshness" not in extra:
        extra["freshness"] = data_freshness(request, db) if db is not None else _freshness(request)
    return TEMPLATES.TemplateResponse(
        request,
        name,
        pages.context(request, **extra),
        status_code=status_code,
        headers=pages.NO_STORE,
    )


def business_today() -> Any:
    return datetime.now(pages.BUSINESS_TZ).date()


def reference_page(
    request: Request,
    db: Session,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    brands = catalog_read.brands(db)
    suppliers = catalog_read.suppliers(db)
    return render(
        request,
        "planner_reference.html",
        status_code,
        db=db,
        manufacturers=service.current_manufacturers(db),
        manufacturer_history=service.manufacturer_history(db),
        containers=service.current_container_types(db),
        container_history=service.container_history(db),
        brands=brands,
        suppliers=suppliers,
        brand_names={b.external_id: b.name for b in brands},
        supplier_names={s.external_id: s.name for s in suppliers},
        origins=ORIGINS,
        today=business_today().isoformat(),
        error=error,
        notice=notice,
    )


def origin_of(data: _OriginFields) -> Origin | None:
    try:
        return Origin.parse(data.origin, data.confirmed_by, data.confirmed_on, business_today())
    except InvalidOrigin:
        return None


def amount(text: str) -> Decimal:
    return Decimal(text.replace(",", "."))


def notice_of(outcome: service.Outcome) -> str:
    return "supply_planner.ui.saved" if outcome == "saved" else "supply_planner.ui.unchanged"


@router.get("/reference")
def reference(request: Request, db: DB, auth: PlannerAdmin, notice: str | None = None) -> Response:
    return reference_page(request, db, notice=NOTICES.get(notice or ""))


@router.post("/manufacturers")
def save_manufacturer(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
    data: Annotated[ManufacturerForm, Form()],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return reference_page(request, db, 422, error="supply_planner.ui.source_required")
    # D-65: a mapping names brands and suppliers of the catalog, not arbitrary numbers.
    known_brands = {b.external_id for b in catalog_read.brands(db)}
    known_suppliers = {s.external_id for s in catalog_read.suppliers(db)}
    if not set(data.brand_ids) <= known_brands or not set(data.supplier_ids) <= known_suppliers:
        return reference_page(request, db, 422, error="supply_planner.ui.unknown_mapping")
    outcome, _ = service.save_manufacturer(
        db,
        auth.actor(request),
        data.manufacturer_id or None,
        service.ManufacturerValues(
            data.name, data.in_module, tuple(data.brand_ids), tuple(data.supplier_ids)
        ),
        origin,
        data.reason,
    )
    if outcome == "missing":
        return reference_page(request, db, 404, error="supply_planner.ui.not_found")
    if data.manufacturer_id == 0:
        return RedirectResponse(f"{REFERENCE_PATH}?notice=manufacturer_added", status_code=303)
    return reference_page(request, db, notice=notice_of(outcome))


@router.post("/container-types")
def save_container_type(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
    data: Annotated[ContainerTypeForm, Form()],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return reference_page(request, db, 422, error="supply_planner.ui.source_required")
    volume, weight = amount(data.volume_m3), amount(data.max_weight_kg)
    if volume <= 0 or weight <= 0:
        return reference_page(request, db, 422, error="supply_planner.ui.positive_required")
    outcome, _ = service.save_container_type(
        db,
        auth.actor(request),
        data.container_type_id or None,
        service.ContainerValues(data.name, volume, weight, data.constraints, data.active),
        origin,
        data.reason,
    )
    if outcome == "missing":
        return reference_page(request, db, 404, error="supply_planner.ui.not_found")
    if data.container_type_id == 0:
        return RedirectResponse(f"{REFERENCE_PATH}?notice=container_type_added", status_code=303)
    return reference_page(request, db, notice=notice_of(outcome))


def _refused(field: str, kind: str) -> RequestValidationError:
    # Field values are never echoed back (core/errors.py): only the place and the kind.
    return RequestValidationError([{"type": kind, "loc": ("body", field), "msg": kind}])


def form_of[M: BaseModel](model: type[M]) -> Callable[[Request], Awaitable[M]]:
    """A form read by a dependency, not by FastAPI before the route's dependencies: declared
    after the access dependency, it is parsed only once the permission is checked — a user
    without the permission gets 403 whatever the body is, a malformed one included (D-70,
    SECURITY_BASELINE §7). Single-valued fields; unknown fields refused by the model."""

    async def dependency(request: Request) -> M:
        try:
            form = await request.form()
        except Exception:
            raise _refused("form", "body_unreadable") from None
        values: dict[str, Any] = {}
        for key in form.keys():
            items = form.getlist(key)
            if len(items) != 1 or not isinstance(items[0], str):
                raise _refused(key, "not_one_text")
            values[key] = items[0]
        try:
            return model.model_validate(values)
        except ValidationError as exc:
            raise RequestValidationError(exc.errors(include_input=False)) from None

    return dependency


def only_fields(*names: str) -> Callable[[Request], Awaitable[None]]:
    """The whole set of fields of an upload form: a field the route does not take, or a field
    sent twice, is refused with 422 instead of being dropped unread (SECURITY_BASELINE §8)."""
    allowed = frozenset(names) | {"csrf_token"}

    async def dependency(request: Request) -> None:
        form = await request.form()
        for key in form.keys():
            if key not in allowed:
                raise _refused(key, "extra_forbidden")
            if len(form.getlist(key)) != 1:
                raise _refused(key, "not_one_value")

    return dependency
