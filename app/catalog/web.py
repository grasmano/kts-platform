"""Catalog reference screens (WP5, D-69): warehouses and their planning roles, warehouses without
Erply, classes of sales document types (``supply_planner.admin``, D-62); the legal entity's name
(``core.settings``), shown only there (D-63).

Every form is validated on the server with unknown fields refused; text fields are trimmed before
their length is checked. Every write needs the CSRF token and is journalled. A creation answers
with a redirect, so reloading the page does not create a second record.
"""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader
from pydantic import Field, StringConstraints
from sqlalchemy.orm import Session

from app.catalog import service
from app.catalog.models import DOCUMENT_CLASSES, WAREHOUSE_ROLES
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import CORE_SETTINGS, SUPPLY_PLANNER_ADMIN
from app.core.credentials import service as credentials
from app.core.origin import ORIGINS, InvalidOrigin, Origin
from app.core.web import pages
from app.core.web.forms import ConfirmedBy, FormModel, IsoDate, OriginKind, TrimmedReason
from app.integrations.erply import read as erply_read

WEB_DIR: Final = Path(__file__).resolve().parent
REFERENCE_PATH: Final = "/catalog/reference"
LEGAL_ENTITY_PATH: Final = "/catalog/legal-entity"
# A document whose type Erply left empty is stored with this mark: a data error, not a type.
NO_TYPE: Final = "?"
# Notices a redirect may name; anything else in the query is ignored.
NOTICES: Final = {"warehouse_added": "catalog.ui.warehouse_added"}

_shell_loader = pages.TEMPLATES.env.loader
assert _shell_loader is not None
_environment = Environment(
    loader=ChoiceLoader([FileSystemLoader(WEB_DIR / "templates"), _shell_loader]),
    autoescape=True,
)
_environment.filters.update(pages.TEMPLATES.env.filters)
TEMPLATES: Final = Jinja2Templates(env=_environment)

router = APIRouter(prefix="/catalog")

CatalogAdmin = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_ADMIN))]
SettingsAdmin = Annotated[AuthContext, Depends(require(CORE_SETTINGS))]


class _OriginFields(FormModel):
    origin: OriginKind
    confirmed_by: ConfirmedBy = ""
    confirmed_on: IsoDate = ""
    reason: TrimmedReason


class WarehouseRoleForm(_OriginFields):
    warehouse_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    role: Annotated[str, Field(pattern=r"^(planning|excluded)$")]


class ManualWarehouseForm(FormModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=256)]
    code: Annotated[str, StringConstraints(strip_whitespace=True, max_length=64)] = ""


class DocumentClassForm(_OriginFields):
    # The type as the import stores it (up to 32 characters); checked against the known types.
    doc_type: Annotated[str, Field(min_length=1, max_length=32)]
    doc_class: Annotated[str, Field(pattern=r"^(demand|return|transfer|internal|ignore)$")]


class LegalEntityForm(FormModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=256)]
    reason: TrimmedReason


def render(request: Request, name: str, status_code: int = 200, **extra: Any) -> Response:
    return TEMPLATES.TemplateResponse(
        request,
        name,
        pages.context(request, **extra),
        status_code=status_code,
        headers=pages.NO_STORE,
    )


def business_today() -> Any:
    return datetime.now(pages.BUSINESS_TZ).date()


def origin_of(data: _OriginFields) -> Origin | None:
    try:
        return Origin.parse(data.origin, data.confirmed_by, data.confirmed_on, business_today())
    except InvalidOrigin:
        return None


def reference_page(
    request: Request,
    db: Session,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    return render(
        request,
        "catalog_reference.html",
        status_code,
        warehouses=service.warehouses(db),
        role_history=service.role_history(db),
        document_types=service.document_types(db, erply_read.sales_document_types(db)),
        class_history=service.class_history(db),
        roles=WAREHOUSE_ROLES,
        classes=DOCUMENT_CLASSES,
        origins=ORIGINS,
        no_type=NO_TYPE,
        today=business_today().isoformat(),
        error=error,
        notice=notice,
    )


def notice_of(outcome: service.Outcome) -> str:
    return "catalog.ui.saved" if outcome == "saved" else "catalog.ui.unchanged"


@router.get("/reference")
def reference(request: Request, db: DB, auth: CatalogAdmin, notice: str | None = None) -> Response:
    return reference_page(request, db, notice=NOTICES.get(notice or ""))


@router.post("/warehouses/role")
def change_warehouse_role(
    request: Request,
    db: DB,
    _w: Write,
    auth: CatalogAdmin,
    data: Annotated[WarehouseRoleForm, Form()],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return reference_page(request, db, 422, error="catalog.ui.source_required")
    outcome = service.set_warehouse_role(
        db, auth.actor(request), data.warehouse_id, data.role, origin, data.reason
    )
    if outcome == "missing":
        return reference_page(request, db, 404, error="catalog.ui.warehouse_missing")
    return reference_page(request, db, notice=notice_of(outcome))


@router.post("/warehouses")
def add_warehouse(
    request: Request,
    db: DB,
    _w: Write,
    auth: CatalogAdmin,
    data: Annotated[ManualWarehouseForm, Form()],
) -> Response:
    service.add_manual_warehouse(db, auth.actor(request), data.name, data.code)
    return RedirectResponse(f"{REFERENCE_PATH}?notice=warehouse_added", status_code=303)


@router.post("/document-types/class")
def change_document_class(
    request: Request,
    db: DB,
    _w: Write,
    auth: CatalogAdmin,
    data: Annotated[DocumentClassForm, Form()],
) -> Response:
    known = {
        view.doc_type for view in service.document_types(db, erply_read.sales_document_types(db))
    }
    if data.doc_type == NO_TYPE or data.doc_type not in known:
        return reference_page(request, db, 404, error="catalog.ui.type_unknown")
    origin = origin_of(data)
    if origin is None:
        return reference_page(request, db, 422, error="catalog.ui.source_required")
    outcome = service.set_document_class(
        db, auth.actor(request), data.doc_type, data.doc_class, origin, data.reason
    )
    return reference_page(request, db, notice=notice_of(outcome))


def active_erply_account(db: Session) -> str | None:
    current = credentials.active(db, "erply")
    return current.account if current is not None else None


def legal_entity_page(
    request: Request, db: Session, status_code: int = 200, *, notice: str | None = None
) -> Response:
    current = service.legal_entity_name(db)
    active = active_erply_account(db)
    return render(
        request,
        "catalog_legal_entity.html",
        status_code,
        current=current,
        names=service.legal_entity_names(db),
        active_account=active,
        # D-69: a name given for another account is not this account's entity.
        account_differs=current is not None and current.erply_account != active,
        notice=notice,
    )


@router.get("/legal-entity")
def legal_entity(request: Request, db: DB, auth: SettingsAdmin) -> Response:
    return legal_entity_page(request, db)


@router.post("/legal-entity")
def name_legal_entity(
    request: Request,
    db: DB,
    _w: Write,
    auth: SettingsAdmin,
    data: Annotated[LegalEntityForm, Form()],
) -> Response:
    outcome = service.name_legal_entity(
        db, auth.actor(request), data.name, data.reason, active_erply_account(db)
    )
    if outcome == "missing":
        return pages.render(request, "error.html", status_code=404, code="E1002")
    return legal_entity_page(request, db, notice=notice_of(outcome))
