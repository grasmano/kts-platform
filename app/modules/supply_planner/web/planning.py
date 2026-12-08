"""The planning table and the module's own navigation (WP6 slice 12; SUP-14, SUP-17, D-47, D-49,
D-65, E03): ``supply_planner.view``; money only with ``supply_planner.financials`` (D-51, D-68).

The table shows each pair's current result: stock, sales of the last 30/90/365 days, goods on the
way, risk, deadline, quantity, the unavoidable deficit apart, every flag; the run's time and its
data's time; "out of date" with the recalculation queued (D-47). It is filtered, sorted and cut
into pages in the database, reading only the columns it shows (SECURITY_BASELINE §8: server-side
paging, at most 500 rows a page). "Recalculate" (``edit``) queues
the run and is journalled. The navigation links the module's screens by permission — the data
quality screen for every viewer (the [P2] carried from WP5 review).
"""

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy.orm import Session

from app.catalog import read as catalog_read
from app.core.audit import journal
from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import (
    SUPPLY_PLANNER_ADMIN,
    SUPPLY_PLANNER_EDIT,
    SUPPLY_PLANNER_FINANCIALS,
    SUPPLY_PLANNER_VIEW,
)
from app.core.jobs.runner import enqueue
from app.modules.supply_planner import DATA_QUALITY_PATH
from app.modules.supply_planner.services import reference, sku
from app.modules.supply_planner.services import run as planning_run
from app.modules.supply_planner.web.freshness import data_freshness
from app.modules.supply_planner.web.reference import render

TABLE_PATH: Final = "/supply-planner/"
SORTS: Final = ("deadline", "risk", "code", "quantity")
PAGE_SIZE: Final = 100

router = APIRouter(prefix="/supply-planner")

Viewer = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_VIEW))]
Planner = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_EDIT))]


def navigation(auth: AuthContext) -> list[tuple[str, str]]:
    """The module's screens this user may open: (path, text key)."""
    return side_menu(auth.permissions)


def side_menu(permissions: frozenset[str]) -> list[tuple[str, str]]:
    """The module's screens these permissions open, for the side menu of its pages."""
    links = [(TABLE_PATH, "supply_planner.ui.nav.table")]
    links.append((DATA_QUALITY_PATH, "supply_planner.ui.nav.data_quality"))
    links.append(("/supply-planner/orders", "supply_planner.ui.nav.orders"))
    if SUPPLY_PLANNER_EDIT in permissions:
        links.append(("/supply-planner/plans", "supply_planner.ui.nav.plans"))
    if SUPPLY_PLANNER_ADMIN in permissions:
        links.append(("/supply-planner/admin/rules", "supply_planner.ui.nav.rules"))
        links.append(("/admin/settings/supply_planner", "supply_planner.ui.nav.settings"))
    return links


def owners(db: Session) -> dict[int, list[int]]:
    """Product id -> manufacturer ids of the module that it belongs to (D-65)."""
    found: dict[int, list[int]] = {}
    manufacturers = [m for m in reference.current_manufacturers(db) if m.in_module]
    for product in sku.module_products(db):
        for m in manufacturers:
            if (
                product.brand_external_id in m.brand_external_ids
                or product.supplier_external_id in m.supplier_external_ids
            ):
                found.setdefault(product.id, []).append(m.manufacturer_id)
    return found


@router.get("/")
def table(
    request: Request,
    db: DB,
    auth: Viewer,
    manufacturer: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
    sort: Annotated[str, Query(pattern=r"^(deadline|risk|code|quantity)$")] = "deadline",
    flagged: Annotated[str, Query(max_length=32, pattern=r"^[a-z_]*$")] = "",
    page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
    limit: Annotated[int, Query(ge=1, le=planning_run.MAX_PAGE)] = PAGE_SIZE,
) -> Response:
    run = planning_run.current_run(db)
    products = {p.id: p for p in sku.module_products(db)}
    belongs = owners(db)
    # In code order, as ``module_products`` gives them; one manufacturer's or all.
    shown = [p for p in products if not manufacturer or manufacturer in belongs.get(p, [])]
    found, total = planning_run.table_page(
        db, shown, flagged=flagged, sort=sort, offset=(page - 1) * limit, limit=limit
    )
    warehouses = {w.id: w for w in catalog_read.warehouses(db)}
    rows = [(r, products[r.product_id], warehouses.get(r.warehouse_id)) for r in found]
    pages = max(1, -(-total // limit))
    return render(
        request,
        "planning_table.html",
        db=db,
        run=run,
        rows=rows,
        total=total,
        page=page,
        pages=pages,
        limit=limit,
        out_of_date=planning_run.out_of_date(db),
        job=planning_run.job_state(db),
        freshness=data_freshness(request, db),
        financials=auth.has(SUPPLY_PLANNER_FINANCIALS),
        can_recalculate=auth.has(SUPPLY_PLANNER_EDIT),
        manufacturers=[m for m in reference.current_manufacturers(db) if m.in_module],
        manufacturer=manufacturer,
        sort=sort,
        sorts=SORTS,
        flagged=flagged,
        nav=navigation(auth),
    )


@router.post("/recalculate")
def recalculate(request: Request, db: DB, _w: Write, auth: Planner) -> Response:
    """ "Recalculate" (SUP-13): one queued job for repeated presses; journalled."""
    job_id = enqueue(db, planning_run.JOB, {}, requested_by=auth.actor(request).login)
    journal.write(
        db,
        auth.actor(request),
        module="supply_planner",
        action="supply_planner.recalculation_requested",
        object_type="job",
        object_id=job_id,
        details={},
    )
    return RedirectResponse(TABLE_PATH, status_code=303)
