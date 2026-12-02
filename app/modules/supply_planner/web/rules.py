"""The business rule registry screen (WP6 slice 12; SUP-15, D-49): ``supply_planner.admin``.

Each rule shows its question, value and status. The administrator sets a value (rules with
choices, Q-32) or confirms the current one with "confirmed by KTS", naming who and when; "manual"
keeps it an assumption. Forms validated on the server, CSRF, journal.
"""

from typing import Annotated, Final

from fastapi import APIRouter, Depends, Form, Path, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.orm import Session

from app.core.auth.deps import DB, AuthContext, Write, require
from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN
from app.core.origin import ORIGINS
from app.modules.supply_planner.services import rules
from app.modules.supply_planner.web.reference import (
    _OriginFields,
    business_today,
    notice_of,
    origin_of,
    render,
)

RULES_PATH: Final = "/supply-planner/admin/rules"
router = APIRouter(prefix="/supply-planner/admin")

PlannerAdmin = Annotated[AuthContext, Depends(require(SUPPLY_PLANNER_ADMIN))]
Code = Annotated[str, Path(max_length=32, pattern=r"^[a-z0-9_]+$")]


class RuleForm(_OriginFields):
    value: Annotated[str, Field(max_length=32, pattern=r"^[a-zA-Z0-9_]+$")]


def page(
    request: Request,
    db: Session,
    status_code: int = 200,
    *,
    error: str | None = None,
    notice: str | None = None,
) -> Response:
    return render(
        request,
        "planner_rules.html",
        status_code,
        db=db,
        states=list(rules.current(db).values()),
        origins=ORIGINS,
        today=business_today().isoformat(),
        error=error,
        notice=notice,
    )


@router.get("/rules")
def rules_page(request: Request, db: DB, auth: PlannerAdmin) -> Response:
    return page(request, db)


@router.post("/rules/{code}")
def save_rule(
    request: Request,
    db: DB,
    _w: Write,
    auth: PlannerAdmin,
    code: Code,
    data: Annotated[RuleForm, Form()],
) -> Response:
    origin = origin_of(data)
    if origin is None:
        return page(request, db, 422, error="supply_planner.ui.source_required")
    try:
        outcome = rules.save(db, auth.actor(request), code, data.value, origin, data.reason)
    except rules.InvalidValue:
        return page(request, db, 422, error="supply_planner.ui.invalid.rule_value")
    if outcome == "missing":
        return page(request, db, 404, error="supply_planner.ui.not_found")
    return page(request, db, notice=notice_of(outcome))
