"""Forms of the SKU card sent once (review WP6, SP01).

Every form of the card carries a one-time token made when the card was shown. The first send of
the form claims the token in the same transaction as the change; sending the same form again —
a reload of the answer, a double click — finds the token claimed and changes nothing, so an
override of +10 is never applied twice and an inbound of 50 never becomes 100. Two sends at once
meet on the primary key: the second waits for the first and then finds the token claimed.
"""

import secrets
from datetime import timedelta
from typing import Final

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.types import utc_now
from app.modules.supply_planner.models import FormSubmission

KEEP: Final = timedelta(days=30)  # a page open longer than this has to be reloaded


def new_token() -> str:
    return secrets.token_urlsafe(24)


def claim(db: Session, token: str) -> bool:
    """True — the first send of this form; False — it was handled before."""
    now = utc_now()
    db.execute(delete(FormSubmission).where(FormSubmission.created_at < now - KEEP))
    claimed = db.execute(
        insert(FormSubmission)
        .values(token=token, created_at=now)
        .on_conflict_do_nothing(index_elements=["token"])
        .returning(FormSubmission.token)
    ).first()
    return claimed is not None
