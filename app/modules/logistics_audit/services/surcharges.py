"""Variable surcharges by period and a verdict on every surcharge line of an invoice (R073, R080,
R102).

Fuel, energy and road fees are in no offer: both refer to "the table on dpd.com.pl" (question 6),
and where the road fee comes from is not known at all. Their rates are dated rows of
``surcharge_rate``; an invoice line without a rate for its day is ``MISSING_TARIFF``, never
priced by guess (R080). The only kind of rate so far is a fixed amount per line: on the August
invoice energy and road fees are a single amount throughout, while the fuel formula is not a
percentage of the base price nor a euro amount per band, so it waits for the customer's table.

The period is chosen by the service date, else the sending date, as a price-list version is
(R068). The reference is read once per analysis, not once per line.
"""

import logging
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers.dpd_invoice import CARRIER
from app.modules.logistics_audit.models import (
    AuditResult,
    AuditRule,
    AuditStatus,
    ChargeLine,
    ServiceKind,
    Shipment,
    SurchargeBasis,
    SurchargeRate,
)
from app.modules.logistics_audit.services.tolerances import Tolerances

logger = logging.getLogger(__name__)

OBJECT_TYPE = "surcharge_rate"
# The invoice's own names of the variable surcharges; fuel comes in three weight bands.
SURCHARGE_CHARGES = frozenset(
    {
        "Fuel fee 0-20 kg",
        "Fuel fee 20-31,5 kg",
        "Fuel fee over 31,5 kg",
        "Energy fee",
        "Road fee",
    }
)
SERVICE_KINDS = frozenset({ServiceKind.DOMESTIC.value, ServiceKind.INTERNATIONAL.value})
CURRENCIES = frozenset({"PLN", "EUR"})
# The invoice has no currency column; every amount is in PLN (D04).
INVOICE_CURRENCY = "PLN"
GROSZ = Decimal("0.01")
SHOWN_PERCENT = Decimal("0.1")
HUNDRED = Decimal(100)


class SurchargeReason(StrEnum):
    OK = "ok"
    OVERCHARGE = "overcharge"
    UNDERCHARGE = "undercharge"
    NO_DATE = "no_date"
    NO_RATE = "no_rate"
    FOREIGN_CURRENCY = "foreign_currency"


@dataclass(frozen=True)
class SurchargeReference:
    """Every surcharge period of a carrier, read once for an analysis."""

    rates: tuple[SurchargeRate, ...]

    def rate_on(self, service_kind: str, charge_type: str, day: date) -> SurchargeRate | None:
        # Periods of one charge never overlap, so at most one row matches.
        for rate in self.rates:
            if (
                rate.service_kind == service_kind
                and rate.charge_type == charge_type
                and rate.valid_from <= day <= rate.valid_to
            ):
                return rate
        return None


def load_reference(session: Session, carrier: str) -> SurchargeReference:
    return SurchargeReference(
        tuple(session.scalars(select(SurchargeRate).where(SurchargeRate.carrier == carrier)))
    )


def add_surcharge_rate(
    factory: sessionmaker[Session],
    settings: Settings,
    *,
    service_kind: str,
    charge_type: str,
    valid_from: date,
    valid_to: date,
    amount: Decimal,
    currency: str,
    source: str,
) -> int:
    """Add one period of a surcharge, or raise AppError with nothing written but the journal."""
    actor = settings.actor
    try:
        _check(service_kind, charge_type, valid_from, valid_to, amount, currency, source)
        with session_scope(factory) as session:
            overlap = session.scalars(
                select(SurchargeRate)
                .where(SurchargeRate.carrier == CARRIER)
                .where(SurchargeRate.service_kind == service_kind)
                .where(SurchargeRate.charge_type == charge_type)
                .where(SurchargeRate.valid_from <= valid_to)
                .where(SurchargeRate.valid_to >= valid_from)
            ).first()
            if overlap is not None:
                raise AppError(
                    ErrorCode.SURCHARGE_OVERLAP,
                    charge=charge_type,
                    start=overlap.valid_from.isoformat(),
                    end=overlap.valid_to.isoformat(),
                )
            rate = SurchargeRate(
                carrier=CARRIER,
                service_kind=service_kind,
                charge_type=charge_type,
                valid_from=valid_from,
                valid_to=valid_to,
                basis=SurchargeBasis.LINE_AMOUNT.value,
                amount=amount,
                currency=currency,
                source=source.strip(),
            )
            session.add(rate)
            session.flush()
            audit_record(
                session,
                AuditAction.SURCHARGE_RATE_ADDED,
                Outcome.SUCCESS,
                actor,
                object_type=OBJECT_TYPE,
                object_id=str(rate.id),
                details={"charge": charge_type, "day": valid_from.isoformat()},
            )
            return rate.id
    except AppError as error:
        with session_scope(factory) as session:
            audit_record(
                session,
                AuditAction.SURCHARGE_RATE_ADDED,
                Outcome.REJECTED,
                actor,
                object_type=OBJECT_TYPE,
                details={"error_code": error.code.value},
            )
        logger.warning("surcharge.rate_added.rejected", extra={"error_code": error.code.value})
        raise


def surcharge_results(
    shipment: Shipment, reference: SurchargeReference, tolerances: Tolerances
) -> list[AuditResult]:
    """A verdict on every surcharge line of the shipment, each pointing at its line."""
    day = shipment.service_date or shipment.sending_date
    results = []
    for line in shipment.charge_lines:
        if line.is_header or line.charge_type not in SURCHARGE_CHARGES:
            continue
        rate = (
            None if day is None else reference.rate_on(shipment.service_kind, line.charge_type, day)
        )

        charge = line.charge_type
        if day is None:
            results.append(_verdict(line, None, AuditStatus.MISSING_DATA, SurchargeReason.NO_DATE))
            continue
        if rate is None:
            results.append(
                _verdict(
                    line,
                    None,
                    AuditStatus.MISSING_TARIFF,
                    SurchargeReason.NO_RATE,
                    charge=charge,
                    service_kind=shipment.service_kind,
                    day=day.isoformat(),
                )
            )
            continue
        if rate.currency != INVOICE_CURRENCY:
            results.append(
                _verdict(
                    line,
                    rate,
                    AuditStatus.MISSING_TARIFF,
                    SurchargeReason.FOREIGN_CURRENCY,
                    charge=charge,
                    currency=rate.currency,
                    day=day.isoformat(),
                )
            )
            continue
        expected = rate.amount
        actual = line.amount
        difference = actual - expected
        # Either threshold flags an amount (R102), the charge's own override first (R082).
        tolerance = tolerances.for_charge(charge)
        beyond_absolute = abs(difference) > tolerance.absolute
        beyond_percent = abs(difference) * HUNDRED > tolerance.percent * expected
        if not (beyond_absolute or beyond_percent):
            status, reason = AuditStatus.OK, SurchargeReason.OK
        elif difference > 0:
            status, reason = AuditStatus.OVERCHARGE, SurchargeReason.OVERCHARGE
        else:
            status, reason = AuditStatus.UNDERCHARGE, SurchargeReason.UNDERCHARGE
        result = _verdict(
            line,
            rate,
            status,
            reason,
            charge=charge,
            day=day.isoformat(),
            start=rate.valid_from.isoformat(),
            end=rate.valid_to.isoformat(),
            source=rate.source,
            actual=_money(actual),
            expected=_money(expected),
            tolerance_percent=format(tolerance.percent.normalize(), "f"),
            tolerance_absolute=_money(tolerance.absolute),
            tolerance_charge=tolerance.charge_type,
            difference=_money(abs(difference)),
            percent=(
                str((abs(difference) * HUNDRED / expected).quantize(SHOWN_PERCENT))
                if expected
                else "-"
            ),
        )
        result.expected = expected
        result.actual = actual
        result.difference = difference
        results.append(result)
    return results


def _verdict(
    line: ChargeLine,
    rate: SurchargeRate | None,
    status: AuditStatus,
    reason: SurchargeReason,
    **params: Any,
) -> AuditResult:
    return AuditResult(
        rule=AuditRule.SURCHARGE.value,
        status=status.value,
        reason=reason.value,
        params=params,
        charge_line_id=line.id,
        surcharge_rate_id=None if rate is None else rate.id,
    )


def _check(
    service_kind: str,
    charge_type: str,
    valid_from: date,
    valid_to: date,
    amount: Decimal,
    currency: str,
    source: str,
) -> None:
    def invalid(field: str) -> AppError:
        return AppError(ErrorCode.SURCHARGE_INVALID, field=field)

    if charge_type not in SURCHARGE_CHARGES:
        raise invalid("charge_type")
    if service_kind not in SERVICE_KINDS:
        raise invalid("service_kind")
    if valid_to < valid_from:
        raise invalid("valid_to")
    exponent = amount.as_tuple().exponent
    if (
        not amount.is_finite()
        or amount < 0
        or (isinstance(exponent, int) and exponent < -2 and amount != amount.quantize(GROSZ))
    ):
        raise invalid("amount")
    if currency not in CURRENCIES:
        raise invalid("currency")
    if not source.strip() or len(source.strip()) > 255:
        raise invalid("source")


def _money(value: Decimal) -> str:
    return str(value.quantize(GROSZ, rounding=ROUND_HALF_UP))
