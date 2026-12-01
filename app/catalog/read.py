"""What modules may read from the catalog (D-06): plain values, not models."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.catalog.models import ERPLY, Brand, Supplier


@dataclass(frozen=True)
class Named:
    external_id: int
    name: str
    missing: bool


def brands(db: Session) -> list[Named]:
    rows = db.scalars(
        select(Brand).where(Brand.source_system == ERPLY).order_by(Brand.name, Brand.external_id)
    ).all()
    return [Named(r.external_id, r.name, r.missing_since is not None) for r in rows]


def suppliers(db: Session) -> list[Named]:
    rows = db.scalars(
        select(Supplier)
        .where(Supplier.source_system == ERPLY)
        .order_by(Supplier.name, Supplier.external_id)
    ).all()
    return [Named(r.external_id, r.name, r.missing_since is not None) for r in rows]
