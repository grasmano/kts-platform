"""Changes to catalog reference data (WP5, D-69): every change is a new version with its author,
reason and origin class (D-61), written to the journal in the same transaction.

Concurrent changes of the same warehouse or document type are serialised: the warehouse row is
locked, a document type takes a transaction-scoped advisory lock on its key. A change that would
repeat the current value adds no version.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.catalog.models import (
    DOCUMENT_CLASSES,
    MANUAL,
    SALES,
    WAREHOUSE_ROLES,
    DocumentTypeClass,
    LegalEntity,
    LegalEntityName,
    Warehouse,
    WarehouseRole,
)
from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.core.types import utc_now

MODULE: Final = "catalog"

# Journal detail keys of the catalog's actions (registered by ``app.catalog.register``).
DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "catalog.warehouse_role_set": ("before", "after", "origin", "reason"),
    "catalog.warehouse_added": ("source_system",),
    "catalog.document_class_set": ("doc_type", "before", "after", "origin", "reason"),
    "catalog.legal_entity_named": ("changed", "reason", "account_bound"),
}

Outcome = Literal["saved", "unchanged", "missing"]


class InvalidValue(ValueError):
    """A value outside the allowed set; the form validation should have stopped it."""


@dataclass(frozen=True)
class WarehouseView:
    warehouse: Warehouse
    role: WarehouseRole | None


@dataclass(frozen=True)
class DocumentTypeView:
    doc_type: str
    lines: int
    last_date: date | None
    current: DocumentTypeClass | None


def legal_entity(db: Session) -> LegalEntity | None:
    return db.scalars(select(LegalEntity).order_by(LegalEntity.id).limit(1)).first()


def legal_entity_name(db: Session) -> LegalEntityName | None:
    return db.scalars(
        select(LegalEntityName).where(LegalEntityName.valid_to.is_(None)).limit(1)
    ).first()


def legal_entity_names(db: Session, limit: int = 50) -> list[LegalEntityName]:
    return list(
        db.scalars(
            select(LegalEntityName)
            .order_by(LegalEntityName.valid_from.desc(), LegalEntityName.id.desc())
            .limit(limit)
        ).all()
    )


def name_legal_entity(
    db: Session, actor: Actor, name: str, reason: str, erply_account: str | None
) -> Outcome:
    """A new version of the name, bound to the Erply account active now (D-69): a later account
    shows the name as given for another account until it is named again."""
    entity = db.scalars(
        select(LegalEntity).order_by(LegalEntity.id).limit(1).with_for_update()
    ).first()
    if entity is None:
        return "missing"
    current = legal_entity_name(db)
    if current is not None and current.name == name and current.erply_account == erply_account:
        return "unchanged"
    now = utc_now()
    if current is not None:
        current.valid_to = now
        db.flush()
    db.add(
        LegalEntityName(
            legal_entity_id=entity.id,
            name=name,
            erply_account=erply_account,
            reason=reason,
            valid_from=now,
            created_by_user_id=actor.user_id,
            created_by_login=actor.login[:64],
        )
    )
    db.flush()
    # A company name, not personal data; the journal keeps that it changed and why.
    journal.write(
        db,
        actor,
        module=MODULE,
        action="catalog.legal_entity_named",
        object_type="legal_entity",
        object_id=entity.id,
        details={"changed": True, "reason": reason, "account_bound": erply_account is not None},
    )
    return "saved"


def current_roles(db: Session) -> dict[int, WarehouseRole]:
    rows = db.scalars(select(WarehouseRole).where(WarehouseRole.valid_to.is_(None))).all()
    return {row.warehouse_id: row for row in rows}


def warehouses(db: Session) -> list[WarehouseView]:
    roles = current_roles(db)
    rows = db.scalars(
        select(Warehouse).order_by(Warehouse.source_system, Warehouse.name, Warehouse.id)
    ).all()
    return [WarehouseView(row, roles.get(row.id)) for row in rows]


def role_history(db: Session, limit: int = 50) -> list[tuple[WarehouseRole, Warehouse]]:
    rows = db.execute(
        select(WarehouseRole, Warehouse)
        .join(Warehouse, Warehouse.id == WarehouseRole.warehouse_id)
        .order_by(WarehouseRole.valid_from.desc(), WarehouseRole.id.desc())
        .limit(limit)
    ).all()
    return [(role, warehouse) for role, warehouse in rows]


def _close_and_add(
    db: Session,
    current: WarehouseRole | DocumentTypeClass | None,
    row: WarehouseRole | DocumentTypeClass,
) -> None:
    now = utc_now()
    if current is not None:
        current.valid_to = now
        # The closing reaches the database before the new current row: one current row per key.
        db.flush()
    row.valid_from = now
    db.add(row)
    db.flush()


def set_warehouse_role(
    db: Session, actor: Actor, warehouse_id: int, role: str, origin: Origin, reason: str
) -> Outcome:
    if role not in WAREHOUSE_ROLES:
        raise InvalidValue(role)
    warehouse = db.scalars(
        select(Warehouse).where(Warehouse.id == warehouse_id).with_for_update()
    ).first()
    if warehouse is None:
        return "missing"
    current = db.scalars(
        select(WarehouseRole).where(
            WarehouseRole.warehouse_id == warehouse_id, WarehouseRole.valid_to.is_(None)
        )
    ).first()
    if current is not None and current.role == role and origin.same_as(current):
        return "unchanged"
    _close_and_add(
        db,
        current,
        WarehouseRole(
            warehouse_id=warehouse_id,
            role=role,
            origin=origin.kind,
            confirmed_by=origin.confirmed_by,
            confirmed_on=origin.confirmed_on,
            reason=reason,
            created_by_user_id=actor.user_id,
            created_by_login=actor.login[:64],
        ),
    )
    journal.write(
        db,
        actor,
        module=MODULE,
        action="catalog.warehouse_role_set",
        object_type="warehouse",
        object_id=warehouse_id,
        details={
            "before": current.role if current is not None else None,
            "after": role,
            "origin": origin.kind,
            "reason": reason,
        },
    )
    return "saved"


def add_manual_warehouse(db: Session, actor: Actor, name: str, code: str | None) -> Warehouse:
    """A planning warehouse without Erply (CAT-03). Its key is the next number among manual
    warehouses; the unique key and a transaction lock keep two additions apart."""
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext("catalog.manual_warehouse"))))
    last = db.scalar(
        select(func.max(Warehouse.external_id)).where(Warehouse.source_system == MANUAL)
    )
    warehouse = Warehouse(
        source_system=MANUAL,
        external_id=(last or 0) + 1,
        name=name.strip(),
        code=(code or "").strip() or None,
        synced_at=utc_now(),
    )
    db.add(warehouse)
    db.flush()
    journal.write(
        db,
        actor,
        module=MODULE,
        action="catalog.warehouse_added",
        object_type="warehouse",
        object_id=warehouse.id,
        details={"source_system": MANUAL},
    )
    return warehouse


def current_classes(db: Session, source: str = SALES) -> dict[str, DocumentTypeClass]:
    rows = db.scalars(
        select(DocumentTypeClass).where(
            DocumentTypeClass.document_source == source, DocumentTypeClass.valid_to.is_(None)
        )
    ).all()
    return {row.doc_type: row for row in rows}


def document_types(
    db: Session, seen: Sequence[tuple[str, int, date | None]]
) -> list[DocumentTypeView]:
    """Every sales document type seen in the data or classified before, with its current class.
    ``seen`` comes from the integration's read interface: (type, lines, last document date)."""
    classes = current_classes(db)
    found = {doc_type: (lines, last) for doc_type, lines, last in seen}
    names = sorted(set(found) | set(classes))
    return [
        DocumentTypeView(
            name, found.get(name, (0, None))[0], found.get(name, (0, None))[1], classes.get(name)
        )
        for name in names
    ]


def class_history(db: Session, limit: int = 50) -> list[DocumentTypeClass]:
    return list(
        db.scalars(
            select(DocumentTypeClass)
            .order_by(DocumentTypeClass.valid_from.desc(), DocumentTypeClass.id.desc())
            .limit(limit)
        ).all()
    )


def set_document_class(
    db: Session, actor: Actor, doc_type: str, doc_class: str, origin: Origin, reason: str
) -> Outcome:
    if doc_class not in DOCUMENT_CLASSES:
        raise InvalidValue(doc_class)
    key = f"catalog.document_class:{SALES}:{doc_type}"
    db.execute(select(func.pg_advisory_xact_lock(func.hashtext(key))))
    current = current_classes(db).get(doc_type)
    if current is not None and current.doc_class == doc_class and origin.same_as(current):
        return "unchanged"
    _close_and_add(
        db,
        current,
        DocumentTypeClass(
            document_source=SALES,
            doc_type=doc_type,
            doc_class=doc_class,
            origin=origin.kind,
            confirmed_by=origin.confirmed_by,
            confirmed_on=origin.confirmed_on,
            reason=reason,
            created_by_user_id=actor.user_id,
            created_by_login=actor.login[:64],
        ),
    )
    journal.write(
        db,
        actor,
        module=MODULE,
        action="catalog.document_class_set",
        object_type="document_type",
        object_id=f"{SALES}:{doc_type}",
        details={
            "doc_type": doc_type,
            "before": current.doc_class if current is not None else None,
            "after": doc_class,
            "origin": origin.kind,
            "reason": reason,
        },
    )
    return "saved"
