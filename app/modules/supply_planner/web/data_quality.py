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


@router.get(DATA_QUALITY_PATH)
def data_quality_page(
    request: Request, db: DB, auth: PlannerViewer, page: PageNumber = 1, rpage: PageNumber = 1
) -> Response:
    report = data_quality.report(db)
    first, end, pages = window(len(report.products), page)
    rfirst, rend, rpages = window(len(report.reserve_mismatches), rpage)
    return render(
        request,
        "data_quality.html",
        report=report,
        products=report.products[first:end],
        products_page=(min(page, pages), pages, first + 1, end),
        reserve=report.reserve_mismatches[rfirst:rend],
        reserve_page=(min(rpage, rpages), rpages, rfirst + 1, rend),
        critical=data_quality.CRITICAL,
        assumption=data_quality.ASSUMPTION,
        can_fix=auth.has(SUPPLY_PLANNER_ADMIN),
    )
