"""Freshness of the data behind the module's screens (E03, ERP-08, D-47).

Every screen of the module shows when each data set was last read successfully and marks it
"data is stale" past its threshold. The state comes from the integrations registered with the
core — the same rows as on the Integrations page — so the module does not depend on Erply (D-06).
"""

from collections.abc import Sequence

from fastapi import Request
from sqlalchemy.orm import Session

from app.core.credentials import service as credentials
from app.core.web.integration_routes import environment_of, key_ids


def data_freshness(request: Request, db: Session) -> list[credentials.DatasetStatus]:
    """Each data set of every integration that reports one, in registration order."""
    rows: list[credentials.DatasetStatus] = []
    for item in credentials.INTEGRATIONS.values():
        if item.status is not None:
            found: Sequence[credentials.DatasetStatus] = item.status(
                db, environment_of(request), key_ids(request)
            )
            rows.extend(found)
    return rows
