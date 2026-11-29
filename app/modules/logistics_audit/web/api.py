"""HTTP API of the module for its screens (ported from ``api_analyses``, ``api_imports`` and
``api_settings`` of kts-logistics-auditor; R054, R084-R087, R097, R100, R108).

Thin routes over the services, as before: a failure is an ``AppError`` and reaches the person as
a catalogued message through the platform's error handler (R045). What the port changes:

- every route signs in and holds a module permission: ``view`` reads results, ``operate``
  uploads, checks and manages loaded files, ``admin`` changes thresholds and the retention
  period (audit §10.6);
- every change carries the platform's CSRF protection (``Write``);
- opening a shipment card and exporting a report are journaled: both show personal data;
- the backup routes are gone: the platform backs up (WP8).

Amounts travel as strings, never as binary floats (R002); a decimal comma is read as a point.
"""

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from app.core.auth.deps import Write, WriteUpload
from app.modules.logistics_audit.audit import AuditAction, Outcome, record_separately
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.dpd_invoice import CARRIER, KNOWN_CHARGE_TYPES
from app.modules.logistics_audit.models import AuditRule, AuditStatus, SourceType
from app.modules.logistics_audit.services.products import products_tab
from app.modules.logistics_audit.services.report import build_report
from app.modules.logistics_audit.services.results import (
    analysis_row_json,
    analysis_summary,
    list_analyses,
)
from app.modules.logistics_audit.services.retention import delete_files, loaded_files, set_retention
from app.modules.logistics_audit.services.shipment_results import (
    ShipmentFilter,
    SortKey,
    list_shipments,
    shipment_card,
)
from app.modules.logistics_audit.services.tabs import tab_counts
from app.modules.logistics_audit.services.technical_limit import technical_limit_tab
from app.modules.logistics_audit.services.tolerances import (
    load_tolerances,
    load_weight_tolerance,
    remove_tolerance,
    set_tolerance,
    set_weight_tolerance,
)
from app.modules.logistics_audit.services.workflow import (
    check,
    check_upload_length,
    import_upload,
    reserve_upload,
    upload_json,
)
from app.modules.logistics_audit.web.context import (
    Administrator,
    Operator,
    Viewer,
    module_settings,
    request_language,
    sessions,
)

PREFIX = "/api/logistics-audit"
# The upload route: it gets the platform's larger body limit (SECURITY_BASELINE §13).
UPLOAD_PATH = f"{PREFIX}/imports"

router = APIRouter(prefix=PREFIX)

DEFAULT_PAGE_SIZE = 50
# The server always pages (SECURITY_BASELINE §7, limit <= 500): the screen's "all" (R120) asks
# for pages of this size one after another.
MAX_PAGE_SIZE = 500
# Far beyond any invoice, and small enough that the offset stays an ordinary integer.
MAX_PAGE = 1_000_000
# A consignment number, a reference or an article: short.
MAX_SEARCH = 100
# Far beyond a month of invoices and daily order files.
MAX_CHOSEN_FILES = 1000
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
UPLOAD_KINDS = frozenset(item.value for item in SourceType)

Charge = Annotated[str, StringConstraints(min_length=1, max_length=128)]
# Long enough for any threshold a person means, short enough to refuse junk before parsing it.
Amount = Annotated[str, StringConstraints(max_length=16)]
GROSZ = Decimal("0.01")


class Command(BaseModel):
    """A JSON body of the module: an unknown field refuses the request, it is never ignored
    (SECURITY_BASELINE §7); a misspelt or misplaced field would otherwise change something else."""

    model_config = ConfigDict(extra="forbid")


# --- analyses ----------------------------------------------------------------------------------


@router.get("/analyses")
def analyses(request: Request, auth: Viewer) -> dict[str, Any]:
    with sessions(request)() as session:
        return {"analyses": [analysis_row_json(row) for row in list_analyses(session)]}


class CheckRequest(Command):
    # The loaded files the person chose: invoice files and order files together (R108).
    files: Annotated[list[int], Field(max_length=MAX_CHOSEN_FILES)]


@router.post("/analyses")
def check_now(request: Request, _w: Write, auth: Operator, body: CheckRequest) -> dict[str, Any]:
    """The "Check" button: save an analysis of exactly the chosen files (R108, R084)."""
    return check(sessions(request), module_settings(request, auth), body.files)


@router.get("/analyses/{run_id}")
def analysis(request: Request, auth: Viewer, run_id: int) -> dict[str, Any]:
    with sessions(request)() as session:
        summary = analysis_summary(session, run_id)
        # The figures beside the tabs' names (R124).
        summary["tabs"] = tab_counts(session, run_id)
        return summary


@router.get("/analyses/{run_id}/export")
def export(request: Request, auth: Viewer, run_id: int) -> Response:
    """The analysis as an Excel report to save (R089)."""
    factory = sessions(request)
    with factory() as session:
        content = build_report(session, run_id, request_language(request))
    record_separately(
        factory,
        AuditAction.REPORT_EXPORTED,
        Outcome.SUCCESS,
        auth.actor(request),
        object_type="analysis",
        object_id=str(run_id),
    )
    return Response(
        content,
        media_type=XLSX,
        headers={"Content-Disposition": f'attachment; filename="analysis-{run_id}.xlsx"'},
    )


@router.get("/analyses/{run_id}/technical-limit")
def technical_limit(request: Request, auth: Viewer, run_id: int) -> dict[str, Any]:
    """The "Technical limit" tab: is each charge well founded by the customer's weight (R112)?"""
    with sessions(request)() as session:
        return technical_limit_tab(session, run_id)


@router.get("/analyses/{run_id}/products")
def products(request: Request, auth: Viewer, run_id: int) -> dict[str, Any]:
    """The "By product" tab: our weight and the spread of DPD's weights of each product (R113)."""
    with sessions(request)() as session:
        return products_tab(session, run_id)


@router.get("/analyses/{run_id}/shipments")
def shipments(
    request: Request,
    auth: Viewer,
    run_id: int,
    status: AuditStatus | None = None,
    rule: AuditRule | None = None,
    charge: Annotated[str | None, Query(max_length=128)] = None,
    view: Literal["problems", "unchecked"] | None = None,
    q: Annotated[str | None, Query(max_length=MAX_SEARCH)] = None,
    page: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 1,
    page_size: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    sort: SortKey | None = None,
    order: Literal["asc", "desc"] = "asc",
) -> dict[str, Any]:
    filters = ShipmentFilter(
        status=status.value if status else None,
        rule=rule.value if rule else None,
        charge=charge,
        view=view,
        q=q,
        sort=sort,
        descending=order == "desc",
    )
    with sessions(request)() as session:
        return list_shipments(
            session,
            run_id,
            filters,
            page,
            page_size,
            request_language(request),
        )


@router.get("/analyses/{run_id}/shipments/{shipment_id}")
def shipment(request: Request, auth: Viewer, run_id: int, shipment_id: int) -> dict[str, Any]:
    factory = sessions(request)
    with factory() as session:
        card = shipment_card(session, run_id, shipment_id, request_language(request))
    record_separately(
        factory,
        AuditAction.SHIPMENT_VIEWED,
        Outcome.SUCCESS,
        auth.actor(request),
        object_type="shipment",
        object_id=str(shipment_id),
    )
    return card


# --- imports -----------------------------------------------------------------------------------


@router.post("/imports")
async def upload(request: Request, _w: WriteUpload, auth: Operator) -> dict[str, Any]:
    """Add one file to the check (R026, R108). The form is read here rather than through
    declared form parameters: those are parsed, and the whole body spooled, before any code of
    the route runs, and the declared length has to be checked first (R031)."""
    factory, settings = sessions(request), module_settings(request, auth)
    await run_in_threadpool(reserve_upload, factory, settings)
    await run_in_threadpool(
        check_upload_length, factory, settings, request.headers.get("content-length")
    )
    try:
        async with request.form(max_files=1, max_fields=1) as form:
            kind, file = form.get("kind"), form.get("file")
            # Without a kind the program tells the file's kind by itself (R108).
            if kind is not None and (not isinstance(kind, str) or kind not in UPLOAD_KINDS):
                raise AppError(ErrorCode.VALIDATION_FAILED)
            if not isinstance(file, UploadFile):
                raise AppError(ErrorCode.VALIDATION_FAILED)
            chosen = SourceType(kind) if kind is not None else None
            result = await run_in_threadpool(
                import_upload, factory, settings, chosen, file.file, file.filename or ""
            )
    except HTTPException as exc:
        # Starlette refuses a malformed form, or one with extra parts, this way.
        raise AppError(ErrorCode.VALIDATION_FAILED) from exc
    return await run_in_threadpool(upload_json, factory, result)


# --- settings ----------------------------------------------------------------------------------


class ThresholdChange(Command):
    # None: the global threshold; a charge: its override.
    charge: Charge | None = None
    percent: Amount
    absolute: Amount


class OverrideRemoval(Command):
    charge: Charge


class WeightChange(Command):
    percent: Amount
    kg: Amount


class RetentionChange(Command):
    # Whole days as the person typed them; empty clears the period.
    days: Amount


class FilesDeletion(Command):
    files: Annotated[list[int], Field(max_length=10_000)]


@router.get("/settings/tolerances")
def tolerances(request: Request, auth: Viewer) -> dict[str, Any]:
    with sessions(request)() as session:
        return _tolerances_json(session)


@router.put("/settings/tolerances")
def change(
    request: Request, _w: Write, auth: Administrator, body: ThresholdChange
) -> dict[str, Any]:
    factory = sessions(request)
    set_tolerance(
        factory,
        module_settings(request, auth),
        body.charge,
        _number(body.percent, "percent"),
        _number(body.absolute, "absolute"),
    )
    with factory() as session:
        return _tolerances_json(session)


@router.delete("/settings/tolerances")
def remove(
    request: Request, _w: Write, auth: Administrator, body: OverrideRemoval
) -> dict[str, Any]:
    factory = sessions(request)
    remove_tolerance(factory, module_settings(request, auth), body.charge)
    with factory() as session:
        return _tolerances_json(session)


@router.put("/settings/weight")
def change_weight(
    request: Request, _w: Write, auth: Administrator, body: WeightChange
) -> dict[str, Any]:
    """The weight thresholds (R100): a weight differs only beyond both."""
    factory = sessions(request)
    set_weight_tolerance(
        factory,
        module_settings(request, auth),
        _number(body.percent, "percent"),
        _number(body.kg, "kg"),
    )
    with factory() as session:
        return _tolerances_json(session)


@router.get("/settings/files")
def files(request: Request, auth: Operator) -> dict[str, Any]:
    """The loaded files, the checks that used them and the retention period (R097)."""
    with sessions(request)() as session:
        return _files_json(session)


@router.put("/settings/retention")
def change_retention(
    request: Request, _w: Write, auth: Administrator, body: RetentionChange
) -> dict[str, Any]:
    factory = sessions(request)
    set_retention(factory, module_settings(request, auth), body.days)
    with factory() as session:
        return _files_json(session)


@router.delete("/settings/files")
def remove_files(
    request: Request, _w: Write, auth: Operator, body: FilesDeletion
) -> dict[str, Any]:
    """Delete the files the person confirmed, with everything that depends on them (R097)."""
    factory = sessions(request)
    deleted = delete_files(factory, module_settings(request, auth), body.files)
    with factory() as session:
        return {
            "deleted": {
                "files": deleted.files,
                "analyses": deleted.analyses,
                "shipments": deleted.shipments,
                "orders": deleted.orders,
            },
            **_files_json(session),
        }


def _files_json(session: Any) -> dict[str, Any]:
    listing = loaded_files(session)
    return {
        "retention_days": listing.retention_days,
        "files": [
            {
                "id": item.id,
                "kind": item.kind,
                "name": item.name,
                "imported_at": item.imported_at.isoformat(),
                "day": item.day,
                "invoices": item.invoices,
                "shipments": item.shipments,
                "orders": item.orders,
                "analyses": item.analyses,
                "expired": item.expired,
            }
            for item in listing.files
        ],
        "analyses": [
            {"id": run_id, "performed_at": performed.isoformat()}
            for run_id, performed in sorted(listing.analyses.items())
        ],
    }


def _number(text: str, field: str) -> Decimal:
    try:
        value = Decimal(text.strip().replace(",", "."))
    except InvalidOperation as exc:
        raise AppError(ErrorCode.TOLERANCE_INVALID, field=field) from exc
    if not value.is_finite():
        raise AppError(ErrorCode.TOLERANCE_INVALID, field=field)
    return value


def _tolerances_json(session: Any) -> dict[str, Any]:
    loaded = load_tolerances(session, CARRIER)
    weight = load_weight_tolerance(session, CARRIER)
    return {
        "global": _pair(loaded.default.percent, loaded.default.absolute),
        "overrides": [
            {"charge": charge, **_pair(item.percent, item.absolute)}
            for charge, item in sorted(loaded.overrides.items())
        ],
        "charges": sorted(KNOWN_CHARGE_TYPES),
        "weight": {
            "percent": format(weight.percent.normalize(), "f"),
            "kg": format(weight.kg.normalize(), "f"),
        },
    }


def _pair(percent: Decimal, absolute: Decimal) -> dict[str, str]:
    return {
        "percent": format(percent.normalize(), "f"),
        "absolute": str(absolute.quantize(GROSZ)),
    }
