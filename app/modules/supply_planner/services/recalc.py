"""The queue of recalculations (D-47, D-62): a change of planning data asks for the recalculation
of what it touches; repeated asks of the same scope before it runs are one request.

A scope names factories (every warehouse of their products), factory x warehouse pairs, or
everything. The run of a recalculation (WP6, slice 11) takes the pending requests together;
until then a request only waits. Screens show "recalculating" while a request is pending.

A request a run has taken is no longer joined: a change made while that run is going makes a new
request, which the run does not close — the change is never lost (review WP6). Taking and asking
share one lock, so a change still being saved is either taken whole or asked anew.
"""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Final

from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from app.core.audit.journal import Actor
from app.core.types import utc_now
from app.modules.supply_planner.models import RecalcRequest

LOCK: Final = int.from_bytes(hashlib.sha256(b"sp.recalc_request").digest()[:8], "big", signed=True)


@dataclass(frozen=True)
class Scope:
    everything: bool = False
    factories: frozenset[int] = field(default_factory=frozenset)
    pairs: frozenset[tuple[int, int]] = field(default_factory=frozenset)

    @classmethod
    def all(cls) -> "Scope":
        return cls(everything=True)

    @classmethod
    def of_factories(cls, ids: Iterable[int]) -> "Scope":
        return cls(factories=frozenset(ids))

    @classmethod
    def of_pairs(cls, pairs: Iterable[tuple[int, int]]) -> "Scope":
        return cls(pairs=frozenset(pairs))

    def to_json(self) -> dict[str, Any]:
        """A canonical form: the same scope is always the same JSON, so repeats are found."""
        if self.everything:
            return {"all": True, "factories": [], "pairs": []}
        return {
            "all": False,
            "factories": sorted(self.factories),
            "pairs": [list(p) for p in sorted(self.pairs)],
        }


def request(db: Session, actor: Actor, scope: Scope, cause: str) -> int:
    """Queue a recalculation of ``scope``; a pending request of the same scope is reused. Its
    own lock: two changes at once never queue the same scope twice."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})
    wanted = scope.to_json()
    pending = db.scalars(
        select(RecalcRequest).where(
            RecalcRequest.done_at.is_(None),
            RecalcRequest.run_id.is_(None),
            RecalcRequest.scope == wanted,
        )
    ).first()
    if pending is not None:
        return pending.id
    row = RecalcRequest(
        scope=wanted,
        cause=cause[:32],
        requested_at=utc_now(),
        requested_by_login=actor.login[:64],
    )
    db.add(row)
    db.flush()
    return row.id


def pending(db: Session) -> list[RecalcRequest]:
    return list(
        db.scalars(
            select(RecalcRequest).where(RecalcRequest.done_at.is_(None)).order_by(RecalcRequest.id)
        ).all()
    )


def lock(db: Session) -> None:
    """The queue's lock for the transaction (the same one ``request`` takes)."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": LOCK})


def take(db: Session, run_id: int) -> None:
    """The run ``run_id`` takes every request waiting now; later ones stay for the next run. The
    run takes the lock before it reads its context (``lock``)."""
    lock(db)
    db.execute(
        update(RecalcRequest)
        .where(RecalcRequest.done_at.is_(None), RecalcRequest.run_id.is_(None))
        .values(run_id=run_id, started_at=utc_now())
    )


def close(db: Session, run_id: int) -> None:
    """The requests the run took are served."""
    db.execute(
        update(RecalcRequest)
        .where(RecalcRequest.done_at.is_(None), RecalcRequest.run_id == run_id)
        .values(done_at=utc_now())
    )


def release(db: Session, run_id: int) -> None:
    """A run that failed gives its requests back: the next run takes them."""
    db.execute(
        update(RecalcRequest)
        .where(RecalcRequest.done_at.is_(None), RecalcRequest.run_id == run_id)
        .values(run_id=None, started_at=None)
    )


def waiting(db: Session) -> bool:
    """A request no running run has taken."""
    return (
        db.scalar(
            select(RecalcRequest.id)
            .where(RecalcRequest.done_at.is_(None), RecalcRequest.run_id.is_(None))
            .limit(1)
        )
        is not None
    )
