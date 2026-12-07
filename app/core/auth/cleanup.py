"""Ended sessions and one-time links leave the database (SECURITY_BASELINE §16, data minimisation;
ARCHITECTURE §7, ``core.cleanup_sessions``). A session row keeps the address and the browser it
was opened from; a link row the reason an administrator gave. Once a day the worker removes:

- sessions revoked, or past their absolute expiry, more than ``KEEP`` ago;
- one-time links (invitation, password reset) past their expiry more than ``KEEP`` ago.

``KEEP`` (30 days) leaves an ended session visible for a while after an incident; the journal
holds every sign-in, sign-out and revocation for its own 24 months either way (assumption, Gate 5
slice 8, D-73). The user's last sign-in lives on the user row, not on a session, and stays.
The attempt counters prune themselves when they are written (auth.service).
"""

import logging
from datetime import datetime, timedelta
from typing import Final

from sqlalchemy import delete, or_
from sqlalchemy.orm import Session

from app.core.auth.models import AuthToken, UserSession
from app.core.jobs import JobContext, enqueue_daily
from app.core.types import utc_now

JOB: Final = "core.cleanup_sessions"
KEEP: Final = timedelta(days=30)

logger = logging.getLogger(__name__)


def remove_ended(db: Session, now: datetime | None = None) -> tuple[int, int]:
    """Remove sessions and links that ended more than ``KEEP`` ago; how many of each."""
    cutoff = (now or utc_now()) - KEEP
    sessions = db.execute(
        delete(UserSession).where(
            or_(UserSession.revoked_at < cutoff, UserSession.expires_at < cutoff)
        )
    )
    tokens = db.execute(delete(AuthToken).where(AuthToken.expires_at < cutoff))
    return _count(sessions), _count(tokens)


def _count(result: object) -> int:
    """Rows a DELETE removed (a CursorResult; typed as a plain Result)."""
    return int(getattr(result, "rowcount", 0) or 0)


def run(context: JobContext) -> None:
    context.set_step("remove")
    sessions, tokens = remove_ended(context.session)
    # Counters only (ALLOWED_FIELDS of app.core.logging).
    logger.info("auth.cleanup.sessions", extra={"count": sessions})
    logger.info("auth.cleanup.tokens", extra={"count": tokens})


def tick(db: Session, now: datetime | None = None) -> int | None:
    """Queue a cleanup when none was queued in the last day; the queued job id."""
    return enqueue_daily(db, JOB, now)
