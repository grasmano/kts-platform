"""Catalog reference screens (WP5, D-69): warehouses and their planning roles, warehouses without
Erply, classes of sales document types (``supply_planner.admin``, D-62); the legal entity's name
(``core.settings``).

Every form is validated on the server with unknown fields refused; every write needs the CSRF
token and is journalled with the change.
"""

from pathlib import Path
from typing import Annotated, Any, Final

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import Response
from fastapi.templating import Jinja2Templates
from jinja2 import ChoiceLoader, Environment, FileSystemLoader
from pydantic import Field
from sqlalchemy.orm import Session

from app.catalog import service
from app.catalog.models import DOCUMENT_CLASSES, ORIGINS, WAREHOUSE_ROLES
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import CORE_SETTINGS, SUPPLY_PLANNER_ADMIN
from app.core.web import pages
from app.core.web.forms import FormModel, Reason
from app.integrations.erply import read as erply_read

WEB_DIR: Final = Path(__file__).resolve().parent
REFERENCE_PATH: Final = "/catalog/reference"
LEGAL_ENTITY_PATH: Final = "/catalog/legal-entity"

# The catalog's templates first, then the shell's (``base.html``), with the shell's filters.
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

Source = Annotated[str, Field(max_length=256)]
OriginKind = Annotated[str, Field(pattern=r"^(manual|confirmed)$")]


class WarehouseRoleForm(FormModel):
    warehouse_id: Annotated[int, Field(ge=1, le=2**63 - 1)]
    role: Annotated[str, Field(pattern=r"^(planning|excluded)$")]
    origin: OriginKind
    confirmed_source: Source = ""
    reason: Reason


class ManualWarehouseForm(FormModel):
    name: Annotated[str, Field(min_length=2, max_length=256)]
    code: Annotated[str, Field(max_length=64)] = ""


class DocumentClassForm(FormModel):
    doc_type: Annotated[str, Field(pattern=r"^[A-Za-z0-9_]{1,32}$")]
    doc_class: Annotated[str, Field(pattern=r"^(demand|return|transfer|internal|ignore)$")]
    origin: OriginKind
    confirmed_source: Source = ""
    reason: Reason


class LegalEntityForm(FormModel):
    name: Annotated[str, Field(min_length=2, max_length=256)]


def render(request: Request, name: str, status_code: int = 200, **extra: Any) -> Response:
    return TEMPLATES.TemplateResponse(
        request,
        name,
        pages.context(request, **extra),
        status_code=status_code,
        headers=pages.NO_STORE,
    )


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
        legal_entity=service.legal_entity(db),
        roles=WAREHOUSE_ROLES,
        classes=DOCUMENT_CLASSES,
        origins=ORIGINS,
        error=error,
        notice=notice,
    )


def origin_of(kind: str, source: str) -> service.Origin | None:
    try:
        return service.Origin(kind, source.strip() or None)
    except service.InvalidValue:
        return None


def notice_of(outcome: service.Outcome) -> str:
    return "catalog.ui.saved" if outcome == "saved" else "catalog.ui.unchanged"


@router.get("/reference")
def reference(request: Request, db: DB, auth: CatalogAdmin) -> Response:
    return reference_page(request, db)


@router.post("/warehouses/role")
def change_warehouse_role(
    request: Request,
    db: DB,
    _w: Write,
    auth: CatalogAdmin,
    data: Annotated[WarehouseRoleForm, Form()],
) -> Response:
    origin = origin_of(data.origin, data.confirmed_source)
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
    return reference_page(request, db, notice="catalog.ui.warehouse_added")


@router.post("/document-types/class")
def change_document_class(
    request: Request,
    db: DB,
    _w: Write,
    auth: CatalogAdmin,
    data: Annotated[DocumentClassForm, Form()],
) -> Response:
    origin = origin_of(data.origin, data.confirmed_source)
    if origin is None:
        return reference_page(request, db, 422, error="catalog.ui.source_required")
    outcome = service.set_document_class(
        db, auth.actor(request), data.doc_type, data.doc_class, origin, data.reason
    )
    return reference_page(request, db, notice=notice_of(outcome))


def legal_entity_page(
    request: Request, db: Session, status_code: int = 200, *, notice: str | None = None
) -> Response:
    return render(
        request,
        "catalog_legal_entity.html",
        status_code,
        legal_entity=service.legal_entity(db),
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
    outcome = service.name_legal_entity(db, auth.actor(request), data.name)
    if outcome == "missing":
        return pages.render(request, "error.html", status_code=404, code="E1002")
    return legal_entity_page(request, db, notice=notice_of(outcome))
