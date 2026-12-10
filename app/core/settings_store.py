"""Versioned settings in sections with their own permissions (CORE-07, P02, P03, D-63).

A setting is defined in code (key, type, default, allowed values) and belongs to a section. A
section is one area of administration: the platform, integrations, a module, administration and
security. It carries the permission that changes its settings and links to the screens of its
reference data (a module's tariffs, factories, containers). The core registers its own sections;
a module registers its section and settings from its ``register`` function, so a new module adds
its settings without any change here (D-06).

Every change is a new ``core.setting_version`` row with author and time; the previous values stay
visible. Security limits (session lifetimes, lockout) are deliberately not settings: they are
fixed by SECURITY_BASELINE and cannot be weakened from the interface.
"""

import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.audit.models import SettingVersion
from app.core.auth.permissions import (
    ALL_PERMISSIONS,
    CORE_AUDIT_LOG,
    CORE_INTEGRATIONS,
    CORE_SETTINGS,
    CORE_USERS,
)
from app.core.types import utc_now


@dataclass(frozen=True)
class SettingsLink:
    """A screen of the section's reference data, shown to whoever holds ``permission``."""

    path: str
    title_key: str
    permission: str


@dataclass(frozen=True)
class SettingsSection:
    key: str
    title_key: str
    # Changes the section's settings. None: the section only gathers links.
    permission: str | None
    # Every setting key of the section starts with it.
    key_prefix: str
    order: int
    links: tuple[SettingsLink, ...] = ()
    # Shown when the section has nothing to change yet.
    note_key: str | None = None


@dataclass(frozen=True)
class SettingDefinition:
    key: str
    title_key: str
    default: Any
    section: str = "platform"
    choices: tuple[str, ...] = ()
    # Whole numbers only, within the bounds (inclusive). Otherwise the value is text.
    integer: bool = False
    minimum: int | None = None
    maximum: int | None = None
    # A change makes the planning results out of date and queues a recalculation (D-62).
    recalculates: bool = False
    # Values read from the database, as (value, name) pairs: the screen offers them in a list and
    # a change takes one of them or the default (owner, UAT of Gate 5: a number nobody could see
    # was asked for). The value is still stored as the definition says (integer or text).
    options: Callable[[Session], list[tuple[str, str]]] | None = None


WHOLE_NUMBER = re.compile(r"-?[0-9]{1,12}")


class InvalidSettingValue(ValueError):
    pass


SECTIONS: dict[str, SettingsSection] = {}
DEFINITIONS: dict[str, SettingDefinition] = {}


def register_section(section: SettingsSection) -> None:
    """Register a section; registering the same one again is harmless."""
    known = SECTIONS.get(section.key)
    if known is not None:
        if known != section:
            raise ValueError(f"settings section {section.key} is already registered differently")
        return
    named = [section.permission] if section.permission else []
    for permission in [*named, *(link.permission for link in section.links)]:
        if permission not in ALL_PERMISSIONS:
            raise ValueError(f"unknown permission {permission} in section {section.key}")
    if not section.key_prefix.endswith("."):
        raise ValueError(f"key prefix of section {section.key} must end with a dot")
    SECTIONS[section.key] = section


def add_link(section_key: str, link: SettingsLink) -> None:
    """Add a link to a registered section (an integration page delivered later); harmless twice."""
    section = SECTIONS[section_key]
    if link in section.links:
        return
    if link.permission not in ALL_PERMISSIONS:
        raise ValueError(f"unknown permission {link.permission}")
    SECTIONS[section_key] = SettingsSection(
        key=section.key,
        title_key=section.title_key,
        permission=section.permission,
        key_prefix=section.key_prefix,
        order=section.order,
        links=(*section.links, link),
        note_key=section.note_key,
    )


def register_settings(items: Iterable[SettingDefinition]) -> None:
    """Register settings of registered sections; registering the same ones again is harmless."""
    for item in items:
        section = SECTIONS.get(item.section)
        if section is None:
            raise ValueError(f"setting {item.key}: unknown section {item.section}")
        if section.permission is None:
            raise ValueError(f"setting {item.key}: section {item.section} has no settings")
        if not item.key.startswith(section.key_prefix):
            raise ValueError(f"setting {item.key} must start with {section.key_prefix}")
        known = DEFINITIONS.get(item.key)
        if known is not None and known != item:
            raise ValueError(f"setting {item.key} is already registered differently")
        DEFINITIONS[item.key] = item


def definition(key: str) -> SettingDefinition:
    found = DEFINITIONS.get(key)
    if found is None:
        raise KeyError(key)
    return found


def section_of(item: SettingDefinition) -> SettingsSection:
    return SECTIONS[item.section]


def change_permission(item: SettingDefinition) -> str:
    permission = section_of(item).permission
    assert permission is not None  # register_settings refuses settings of a links-only section
    return permission


def area_permissions() -> frozenset[str]:
    """Any of these opens the settings screen: each section's own and its links' permissions."""
    found: set[str] = set()
    for section in SECTIONS.values():
        if section.permission:
            found.add(section.permission)
        found.update(link.permission for link in section.links)
    return frozenset(found)


@dataclass(frozen=True)
class SectionView:
    section: SettingsSection
    # Settings the person may change, each with its current value and recent versions.
    items: list[tuple[SettingDefinition, Any, Sequence[SettingVersion]]]
    links: list[SettingsLink]
    # The offered values of the settings that read them from the database, by setting key.
    options: dict[str, list[tuple[str, str]]] = field(default_factory=dict)


def visible_sections(db: Session, permissions: frozenset[str]) -> list[SectionView]:
    """The sections the person can act in, in order; a section without any is left out."""
    shown: list[SectionView] = []
    for section in sorted(SECTIONS.values(), key=lambda s: (s.order, s.key)):
        can_change = section.permission is not None and section.permission in permissions
        links = [link for link in section.links if link.permission in permissions]
        if not can_change and not links:
            continue
        items = (
            [
                (item, current(db, item.key), history(db, item.key))
                for item in DEFINITIONS.values()
                if item.section == section.key
            ]
            if can_change
            else []
        )
        options = {item.key: item.options(db) for item, _, _ in items if item.options is not None}
        shown.append(SectionView(section=section, items=items, links=links, options=options))
    return shown


def visible_section_titles(permissions: frozenset[str]) -> list[tuple[str, str]]:
    """(key, title key) of the sections the permissions may act in, in order, without reading
    the database: the side menu of the settings pages."""
    return [
        (section.key, section.title_key)
        for section in sorted(SECTIONS.values(), key=lambda s: (s.order, s.key))
        if (section.permission is not None and section.permission in permissions)
        or any(link.permission in permissions for link in section.links)
    ]


def section_permission(section: SettingsSection) -> str:
    """The permission a refusal of the section's page names: its own, else its first link's."""
    if section.permission:
        return section.permission
    return section.links[0].permission if section.links else "settings"


def validate(item: SettingDefinition, raw: str) -> Any:
    value = raw.strip()
    if item.choices and value not in item.choices:
        raise InvalidSettingValue(item.key)
    if item.integer:
        # One optional minus, then 1-12 ASCII digits ("--1" is refused here, not by int()).
        if not WHOLE_NUMBER.fullmatch(value):
            raise InvalidSettingValue(item.key)
        number = int(value)
        if item.minimum is not None and number < item.minimum:
            raise InvalidSettingValue(item.key)
        if item.maximum is not None and number > item.maximum:
            raise InvalidSettingValue(item.key)
        return number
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
    if item.options is not None and str(value) != str(item.default):
        if str(value) not in {option for option, _ in item.options(db)}:
            raise InvalidSettingValue(item.key)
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


# --- the core's own sections and settings

register_section(
    SettingsSection(
        key="platform",
        title_key="ui.settings.section.platform",
        permission=CORE_SETTINGS,
        key_prefix="core.",
        order=10,
    )
)
register_section(
    SettingsSection(
        key="integrations",
        title_key="ui.settings.section.integrations",
        permission=CORE_INTEGRATIONS,
        key_prefix="integrations.",
        order=20,
        links=(SettingsLink("/admin/errors", "ui.admin.errors", CORE_INTEGRATIONS),),
    )
)
register_section(
    SettingsSection(
        key="security",
        title_key="ui.settings.section.security",
        permission=None,
        key_prefix="security.",
        order=90,
        links=(
            SettingsLink("/admin/users", "ui.admin.users", CORE_USERS),
            SettingsLink("/admin/audit", "ui.admin.audit", CORE_AUDIT_LOG),
        ),
    )
)
register_settings(
    [
        SettingDefinition(
            key="core.default_language",
            title_key="ui.settings.core.default_language",
            default="ru",
            section="platform",
            choices=("ru", "en"),
        )
    ]
)
