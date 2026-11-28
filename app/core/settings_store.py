"""Versioned settings (CORE-07, P02).

A setting is defined in code (key, type, default, allowed values). Every change is a new
``core.setting_version`` row with author and time; the previous values stay visible. Security
limits (session lifetimes, lockout) are deliberately not settings: they are fixed by
SECURITY_BASELINE and cannot be weakened from the interface.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.audit.models import SettingVersion
from app.core.types import utc_now


@dataclass(frozen=True)
class SettingDefinition:
    key: str
    title_key: str
    default: Any
    choices: tuple[str, ...] = ()


DEFINITIONS: dict[str, SettingDefinition] = {
    "core.default_language": SettingDefinition(
        key="core.default_language",
        title_key="ui.settings.core.default_language",
        default="ru",
        choices=("ru", "en"),
    ),
}


class InvalidSettingValue(ValueError):
    pass


def definition(key: str) -> SettingDefinition:
    found = DEFINITIONS.get(key)
    if found is None:
        raise KeyError(key)
    return found


def validate(item: SettingDefinition, raw: str) -> Any:
    value = raw.strip()
    if item.choices and value not in item.choices:
        raise InvalidSettingValue(item.key)
    return value


def current(db: Session, key: str) -> Any:
    item = definition(key)
    row = db.scalars(
        select(SettingVersion)
        .where(SettingVersion.key == key, SettingVersion.valid_from <= utc_now())
        .order_by(SettingVersion.valid_from.desc(), SettingVersion.id.desc())
        .limit(1)
    ).first()
    return item.default if row is None else row.value


def history(db: Session, key: str, limit: int = 20) -> Sequence[SettingVersion]:
    return db.scalars(
        select(SettingVersion)
        .where(SettingVersion.key == key)
        .order_by(SettingVersion.valid_from.desc(), SettingVersion.id.desc())
        .limit(limit)
    ).all()


def change(db: Session, actor: Actor, key: str, raw: str, comment: str | None) -> bool:
    item = definition(key)
    value = validate(item, raw)
    before = current(db, key)
    if value == before:
        return False
    now = utc_now()
    db.add(
        SettingVersion(
            key=key,
            value=value,
            valid_from=now,
            created_at=now,
            created_by_user_id=actor.user_id,
            created_by_login=actor.login[:72],
            comment=(comment or "").strip()[:256] or None,
        )
    )
    journal.write(
        db,
        actor,
        module="core",
        action="settings.changed",
        object_type="setting",
        object_id=key,
        details={"key": key, "before": before, "after": value, "comment": comment},
    )
    return True
