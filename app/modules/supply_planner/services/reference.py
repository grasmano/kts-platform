"""Manufacturers and container types (WP5, D-65, D-68, D-69): every change is a new version with
its author, reason and origin class (D-61), journalled in the same transaction.

The entity row is locked while its version changes, so two administrators saving the same
manufacturer or container type at once get one after the other. Saving the current value again
adds no version.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.types import utc_now
from app.modules.supply_planner.models import (
    ContainerType,
    ContainerTypeVersion,
    Manufacturer,
    ManufacturerVersion,
)

MODULE: Final = "supply_planner"
ORIGINS: Final = ("manual", "confirmed")

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.manufacturer_saved": (
        "name",
        "in_module",
        "brands",
        "suppliers",
        "origin",
        "reason",
        "created",
    ),
    "supply_planner.container_type_saved": (
        "name",
        "volume_m3",
        "max_weight_kg",
        "active",
        "origin",
        "reason",
        "created",
    ),
}

Outcome = Literal["saved", "unchanged", "missing"]


class InvalidValue(ValueError):
    pass


@dataclass(frozen=True)
class Origin:
    kind: str
    confirmed_source: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in ORIGINS:
            raise InvalidValue(self.kind)
        if self.kind == "confirmed" and not (self.confirmed_source or "").strip():
            raise InvalidValue("confirmed_source")


@dataclass(frozen=True)
class ManufacturerValues:
    name: str
    in_module: bool
    brand_external_ids: tuple[int, ...]
    supplier_external_ids: tuple[int, ...]


@dataclass(frozen=True)
class ContainerValues:
    name: str
    volume_m3: Decimal
    max_weight_kg: Decimal
    constraints: str | None
    active: bool


def current_manufacturers(db: Session) -> list[ManufacturerVersion]:
    return list(
        db.scalars(
            select(ManufacturerVersion)
            .where(ManufacturerVersion.valid_to.is_(None))
            .order_by(ManufacturerVersion.name, ManufacturerVersion.manufacturer_id)
        ).all()
    )


def current_container_types(db: Session) -> list[ContainerTypeVersion]:
    return list(
        db.scalars(
            select(ContainerTypeVersion)
            .where(ContainerTypeVersion.valid_to.is_(None))
            .order_by(ContainerTypeVersion.name, ContainerTypeVersion.container_type_id)
        ).all()
    )


def manufacturer_history(db: Session, limit: int = 50) -> list[ManufacturerVersion]:
    return list(
        db.scalars(
            select(ManufacturerVersion)
            .order_by(ManufacturerVersion.valid_from.desc(), ManufacturerVersion.id.desc())
            .limit(limit)
        ).all()
    )


def container_history(db: Session, limit: int = 50) -> list[ContainerTypeVersion]:
    return list(
        db.scalars(
            select(ContainerTypeVersion)
            .order_by(ContainerTypeVersion.valid_from.desc(), ContainerTypeVersion.id.desc())
            .limit(limit)
        ).all()
    )


def module_brand_ids(db: Session) -> set[int]:
    """The module's set of brands: every brand of a manufacturer in the module (D-69)."""
    return {
        brand
        for version in current_manufacturers(db)
        if version.in_module
        for brand in version.brand_external_ids
    }


def _same_origin(current: ManufacturerVersion | ContainerTypeVersion, origin: Origin) -> bool:
    return current.origin == origin.kind and current.confirmed_source == origin.confirmed_source


def save_manufacturer(
    db: Session,
    actor: Actor,
    manufacturer_id: int | None,
    values: ManufacturerValues,
    origin: Origin,
    reason: str,
) -> tuple[Outcome, int | None]:
    brands = sorted(set(values.brand_external_ids))
    suppliers = sorted(set(values.supplier_external_ids))
    created = manufacturer_id is None
    if created:
        entity = Manufacturer()
        db.add(entity)
        db.flush()
        current = None
    else:
        found = db.scalars(
            select(Manufacturer).where(Manufacturer.id == manufacturer_id).with_for_update()
        ).first()
        if found is None:
            return "missing", None
        entity = found
        current = db.scalars(
            select(ManufacturerVersion).where(
                ManufacturerVersion.manufacturer_id == entity.id,
                ManufacturerVersion.valid_to.is_(None),
            )
        ).first()
        if (
            current is not None
            and current.name == values.name.strip()
            and current.in_module == values.in_module
            and sorted(current.brand_external_ids) == brands
            and sorted(current.supplier_external_ids) == suppliers
            and _same_origin(current, origin)
        ):
            return "unchanged", entity.id
    now = utc_now()
    if current is not None:
        current.valid_to = now
        db.flush()
    db.add(
        ManufacturerVersion(
            manufacturer_id=entity.id,
            name=values.name.strip(),
            in_module=values.in_module,
            brand_external_ids=brands,
            supplier_external_ids=suppliers,
            origin=origin.kind,
            confirmed_source=origin.confirmed_source,
            reason=reason.strip(),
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
        action="supply_planner.manufacturer_saved",
        object_type="manufacturer",
        object_id=entity.id,
        details={
            "name": values.name.strip(),
            "in_module": values.in_module,
            "brands": brands,
            "suppliers": suppliers,
            "origin": origin.kind,
            "reason": reason.strip(),
            "created": created,
        },
    )
    return "saved", entity.id


def save_container_type(
    db: Session,
    actor: Actor,
    container_type_id: int | None,
    values: ContainerValues,
    origin: Origin,
    reason: str,
) -> tuple[Outcome, int | None]:
    if values.volume_m3 <= 0 or values.max_weight_kg <= 0:
        raise InvalidValue("dimensions")
    constraints = (values.constraints or "").strip() or None
    created = container_type_id is None
    if created:
        entity = ContainerType()
        db.add(entity)
        db.flush()
        current = None
    else:
        found = db.scalars(
            select(ContainerType).where(ContainerType.id == container_type_id).with_for_update()
        ).first()
        if found is None:
            return "missing", None
        entity = found
        current = db.scalars(
            select(ContainerTypeVersion).where(
                ContainerTypeVersion.container_type_id == entity.id,
                ContainerTypeVersion.valid_to.is_(None),
            )
        ).first()
        if (
            current is not None
            and current.name == values.name.strip()
            and current.volume_m3 == values.volume_m3
            and current.max_weight_kg == values.max_weight_kg
            and current.constraints == constraints
            and current.active == values.active
            and _same_origin(current, origin)
        ):
            return "unchanged", entity.id
    now = utc_now()
    if current is not None:
        current.valid_to = now
        db.flush()
    db.add(
        ContainerTypeVersion(
            container_type_id=entity.id,
            name=values.name.strip(),
            volume_m3=values.volume_m3,
            max_weight_kg=values.max_weight_kg,
            constraints=constraints,
            active=values.active,
            origin=origin.kind,
            confirmed_source=origin.confirmed_source,
            reason=reason.strip(),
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
        action="supply_planner.container_type_saved",
        object_type="container_type",
        object_id=entity.id,
        details={
            "name": values.name.strip(),
            "volume_m3": str(values.volume_m3),
            "max_weight_kg": str(values.max_weight_kg),
            "active": values.active,
            "origin": origin.kind,
            "reason": reason.strip(),
            "created": created,
        },
    )
    return "saved", entity.id
