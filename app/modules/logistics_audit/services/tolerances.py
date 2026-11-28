"""Money tolerances: a global threshold per carrier and overrides per charge type (R081-R083);
the weight thresholds beside them (R100).

The settings screen edits them through ``set_tolerance``, ``remove_tolerance`` and
``set_weight_tolerance``; every change is journaled (R044). A price differs when either threshold
is exceeded (R102); a weight only when both are (R100).
"""

from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.db_types import utc_now
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.dpd_invoice import CARRIER, KNOWN_CHARGE_TYPES
from app.modules.logistics_audit.models import MoneyTolerance, WeightTolerance

HUNDRED = Decimal(100)
GROSZ = Decimal("0.01")
# Grams are the finest a person means for a weight threshold.
KG_PLACES = 3
# The largest values the columns hold (app/db_types.py): a larger one is refused as invalid
# before it reaches the database, not failed on the way in.
MAX_ABSOLUTE = Decimal(10) ** (12 - 2)
MAX_KG = Decimal(10) ** (12 - 6)
OBJECT_TYPE = "money_tolerance"
WEIGHT_OBJECT_TYPE = "weight_tolerance"


@dataclass(frozen=True)
class Tolerance:
    percent: Decimal
    absolute: Decimal
    # The charge type of an override; None when the global threshold applies.
    charge_type: str | None


@dataclass(frozen=True)
class Tolerances:
    default: Tolerance
    overrides: dict[str, Tolerance]

    def for_charge(self, charge_type: str) -> Tolerance:
        return self.overrides.get(charge_type, self.default)


def load_tolerances(session: Session, carrier: str) -> Tolerances:
    """The carrier's thresholds; without a global one no price can be judged."""
    rows = session.scalars(select(MoneyTolerance).where(MoneyTolerance.carrier == carrier)).all()
    default = next((row for row in rows if row.charge_type is None), None)
    if default is None:
        raise AppError(ErrorCode.TOLERANCE_MISSING, carrier=carrier)
    return Tolerances(
        default=Tolerance(default.percent, default.absolute, None),
        overrides={
            row.charge_type: Tolerance(row.percent, row.absolute, row.charge_type)
            for row in rows
            if row.charge_type is not None
        },
    )


@dataclass(frozen=True)
class WeightThreshold:
    percent: Decimal
    kg: Decimal


def load_weight_tolerance(session: Session, carrier: str) -> WeightThreshold:
    """The carrier's weight thresholds; without them no weight can be judged."""
    row = session.scalars(select(WeightTolerance).where(WeightTolerance.carrier == carrier)).first()
    if row is None:
        raise AppError(ErrorCode.TOLERANCE_MISSING, carrier=carrier)
    return WeightThreshold(row.percent, row.kg)


def set_weight_tolerance(
    factory: sessionmaker[Session], settings: Settings, percent: Decimal, kg: Decimal
) -> None:
    """Set the weight thresholds; the next analysis judges weights by them (R100)."""
    if not (0 <= percent <= HUNDRED) or _places(percent) > 4:
        raise AppError(ErrorCode.TOLERANCE_INVALID, field="percent")
    if not (0 <= kg < MAX_KG) or _places(kg) > KG_PLACES:
        raise AppError(ErrorCode.TOLERANCE_INVALID, field="kg")
    with session_scope(factory) as session:
        row = session.scalars(
            select(WeightTolerance).where(WeightTolerance.carrier == CARRIER)
        ).first()
        if row is None:
            row = WeightTolerance(carrier=CARRIER)
            session.add(row)
        row.percent = percent
        row.kg = kg
        row.updated_at = utc_now()
        session.flush()
        audit_record(
            session,
            AuditAction.TOLERANCE_WEIGHT_CHANGED,
            Outcome.SUCCESS,
            settings.actor,
            object_type=WEIGHT_OBJECT_TYPE,
            object_id=str(row.id),
            details={"percent": _plain(percent), "kg": _plain(kg)},
        )


def set_tolerance(
    factory: sessionmaker[Session],
    settings: Settings,
    charge_type: str | None,
    percent: Decimal,
    absolute: Decimal,
) -> None:
    """Set the global threshold (``charge_type`` None) or an override for one charge type."""
    if not (0 <= percent <= HUNDRED) or _places(percent) > 4:
        raise AppError(ErrorCode.TOLERANCE_INVALID, field="percent")
    if not (0 <= absolute < MAX_ABSOLUTE) or _places(absolute) > 2:
        raise AppError(ErrorCode.TOLERANCE_INVALID, field="absolute")
    if charge_type is not None and charge_type not in KNOWN_CHARGE_TYPES:
        raise AppError(ErrorCode.TOLERANCE_CHARGE_UNKNOWN, charge=charge_type)
    with session_scope(factory) as session:
        row = _row(session, charge_type)
        if row is None:
            row = MoneyTolerance(carrier=CARRIER, charge_type=charge_type)
            session.add(row)
        row.percent = percent
        row.absolute = absolute
        row.updated_at = utc_now()
        session.flush()
        details: dict[str, object] = {
            "percent": _plain(percent),
            "absolute": str(absolute.quantize(GROSZ)),
        }
        if charge_type is None:
            action = AuditAction.TOLERANCE_GLOBAL_CHANGED
        else:
            action = AuditAction.TOLERANCE_OVERRIDE_CHANGED
            details["charge"] = charge_type
        audit_record(
            session,
            action,
            Outcome.SUCCESS,
            settings.actor,
            object_type=OBJECT_TYPE,
            object_id=str(row.id),
            details=details,
        )


def remove_tolerance(factory: sessionmaker[Session], settings: Settings, charge_type: str) -> None:
    """Drop an override; its charge type falls back to the global threshold."""
    with session_scope(factory) as session:
        row = _row(session, charge_type)
        if row is None:
            raise AppError(ErrorCode.NOT_FOUND)
        row_id = row.id
        session.delete(row)
        audit_record(
            session,
            AuditAction.TOLERANCE_OVERRIDE_REMOVED,
            Outcome.SUCCESS,
            settings.actor,
            object_type=OBJECT_TYPE,
            object_id=str(row_id),
            details={"charge": charge_type},
        )


def _row(session: Session, charge_type: str | None) -> MoneyTolerance | None:
    query = select(MoneyTolerance).where(MoneyTolerance.carrier == CARRIER)
    if charge_type is None:
        query = query.where(MoneyTolerance.charge_type.is_(None))
    else:
        query = query.where(MoneyTolerance.charge_type == charge_type)
    return session.scalars(query).first()


def _places(value: Decimal) -> int:
    exponent = value.normalize().as_tuple().exponent
    return -exponent if isinstance(exponent, int) and exponent < 0 else 0


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")
