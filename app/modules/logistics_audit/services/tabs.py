"""The figures the result's tabs carry beside their names (owner, 30.09.2026, R124).

"Overweight": charges questionable of charges made — questionable are the doubtful ones and those
without basis, both marked on the tab; "Not checked": shipments with a verdict short of data or a
tariff, as the tab's list counts them; "By product": products. Taken from the tabs' own services,
nothing is reckoned anew.
"""

from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from app.modules.logistics_audit.models import AuditResult
from app.modules.logistics_audit.services.products import products_tab
from app.modules.logistics_audit.services.results import UNCHECKED_STATUSES
from app.modules.logistics_audit.services.technical_limit import technical_limit_tab


def tab_counts(session: Session, run_id: int) -> dict[str, Any]:
    limit = technical_limit_tab(session, run_id)["summary"]
    unchecked = session.scalar(
        select(func.count(distinct(AuditResult.shipment_id))).where(
            AuditResult.analysis_run_id == run_id,
            AuditResult.status.in_(UNCHECKED_STATUSES),
        )
    )
    return {
        "limit": {
            "charged": limit["charged"],
            "questionable": limit["unfounded"] + limit["doubtful"],
        },
        "unchecked": unchecked or 0,
        "products": len(products_tab(session, run_id)["products"]),
    }
