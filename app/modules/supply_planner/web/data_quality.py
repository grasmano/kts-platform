"""Data quality screen (CAT-06, D-69): ``supply_planner.view``; read only.

Lists are paged on the server (at most ``PAGE_SIZE`` rows, SECURITY_BASELINE §7); the counts are
over everything. Links to fix the reference data are shown to the module administrator only.
"""

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import Response

from app.core.auth.deps import DB, AuthContext, require
from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN, SUPPLY_PLANNER_VIEW
from app.modules.supply_planner import DATA_QUALITY_PATH
from app.modules.supply_planner.services import data_quality
from app.modules.supply_planner.web.freshness import data_freshness
from app.modules.supply_planner.web.reference import render

PAGE_SIZE: Final = 200

router = APIRouter()

PlannerViewer = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_VIEW))]
PageNumber = Annotated[int, Query(ge=1, le=100_000)]


def window(total: int, page: int) -> tuple[int, int, int]:
    """(first index, end index, last page) of a page; a page past the end shows the last one."""
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(page, pages)
    first = (page - 1) * PAGE_SIZE
    return first, min(first + PAGE_SIZE, total), pages


def paged[T](items: list[T], page: int) -> tuple[list[T], tuple[int, int, int, int]]:
    """One page of a list and its state: (page, last page, first row number, last row number)."""
    first, end, pages = window(len(items), page)
    return items[first:end], (min(page, pages), pages, first + 1, end)


@router.get(DATA_QUALITY_PATH)
def data_quality_page(
    request: Request,
    db: DB,
    auth: PlannerViewer,
    page: PageNumber = 1,
    rpage: PageNumber = 1,
    wpage: PageNumber = 1,
    tpage: PageNumber = 1,
) -> Response:
    """Every list of the screen is paged: products, warehouses, document types, reserve."""
    report = data_quality.report(db)
    products, products_page = paged(report.products, page)
    reserve, reserve_page = paged(report.reserve_mismatches, rpage)
    warehouses, warehouses_page = paged(report.warehouses_without_role, wpage)
    types, types_page = paged(report.unclassified_types, tpage)
    return render(
        request,
        "data_quality.html",
        db=db,
        report=report,
        products=products,
        products_page=products_page,
        reserve=reserve,
        reserve_page=reserve_page,
        warehouses=warehouses,
        warehouses_page=warehouses_page,
        types=types,
        types_page=types_page,
        critical=data_quality.CRITICAL,
        assumption=data_quality.ASSUMPTION,
        can_fix=auth.has(SUPPLY_PLANNER_ADMIN),
        freshness=data_freshness(request, db),
    )
