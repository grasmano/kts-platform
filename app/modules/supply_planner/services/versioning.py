"""Saving a new version of a planning entity (D-61, D-62): one rule for every reference of WP6.

An entity is a stable row; its versions carry the values, the origin class, the reason, the author
and ``valid_from``/``valid_to``. Saving:

- locks the entity row, so two administrators saving the same entity get one after the other;
- adds nothing when the values and the origin are those of the current version ("unchanged");
- otherwise closes the current version and adds a new one, journalled in the same transaction.

The caller queues the recalculation of what the change touches (``recalc.request``).
"""

from collections.abc import Mapping
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.core.types import utc_now

Outcome = Literal["saved", "unchanged", "missing"]

MODULE = "supply_planner"


def current_version(db: Session, version_model: Any, link: str, entity_id: int) -> Any | None:
    return db.scalars(
        select(version_model).where(
            getattr(version_model, link) == entity_id, version_model.valid_to.is_(None)
        )
    ).first()


def save_version(
    db: Session,
    actor: Actor,
    *,
    entity_model: Any,
    version_model: Any,
    link: str,
    entity_id: int | None,
    values: Mapping[str, Any],
    origin: Origin,
    reason: str,
    action: str,
    object_type: str,
    details: Mapping[str, Any],
) -> tuple[Outcome, int | None, Any | None]:
    """(outcome, entity id, the version that was current before — None for a new entity)."""
    created = entity_id is None
    previous = None
    if created:
        entity = entity_model()
        db.add(entity)
        db.flush()
    else:
        entity = db.scalars(
            select(entity_model).where(entity_model.id == entity_id).with_for_update()
        ).first()
        if entity is None:
            return "missing", None, None
        previous = current_version(db, version_model, link, entity.id)
        if (
            previous is not None
            and all(getattr(previous, name) == value for name, value in values.items())
            and origin.same_as(previous)
        ):
            return "unchanged", entity.id, previous
    now = utc_now()
    if previous is not None:
        previous.valid_to = now
        db.flush()
    db.add(
        version_model(
            **{link: entity.id},
            **values,
            origin=origin.kind,
            confirmed_by=origin.confirmed_by,
            confirmed_on=origin.confirmed_on,
            reason=reason,
            valid_from=now,
            created_by_user_id=actor.user_id,
            created_by_login=actor.login[:64],
        )
    )
    db.flush()
    journal.write(
        db,
        actor,
        module=MODULE,
        action=action,
        object_type=object_type,
        object_id=entity.id,
        details={**details, "origin": origin.kind, "reason": reason, "created": created},
    )
    return "saved", entity.id, previous
