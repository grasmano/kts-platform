"""Data quality screen (CAT-06, D-69): ``supply_planner.view``; read only."""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from app.core.auth.deps import DB, AuthContext, require
from app.core.auth.permissions import SUPPLY_PLANNER_VIEW
from app.modules.supply_planner import DATA_QUALITY_PATH
from app.modules.supply_planner.services import data_quality
from app.modules.supply_planner.web.reference import render

router = APIRouter()

PlannerViewer = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_VIEW))]


@router.get(DATA_QUALITY_PATH)
def data_quality_page(request: Request, db: DB, auth: PlannerViewer) -> Response:
    report = data_quality.report(db)
    return render(
        request,
        "data_quality.html",
        report=report,
        critical=data_quality.CRITICAL,
        info=data_quality.INFO,
    )
