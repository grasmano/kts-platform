"""Price of single invoice lines from the fixed fees of the price list in force (R076, R077,
R074i, R075i, R009, R080, R102).

A fixed fee is priced per parcel or per shipment. A line carrying a parcel's number holds one
parcel; a line of the whole shipment holds every parcel. The expected amount is the price times
the parcels it holds, converted at the NBP rate of the sending day where the price is in EUR
(D31), and rounded once by the version's policy: on the real two-parcel shipment the security
amount is the doubled price rounded once, not a rounded amount doubled. The version is chosen by
the service day (R068). Each line gets its own verdict, pointing at the line, the version and
the rate.

Which charges are priced here is an explicit list: the fixed fees of the two price lists, each
checked against the real invoices first (D34). The zone fee depends on the recipient's postal
code in a DPD table the project does not have: it is ``MISSING_TARIFF`` until that table exists
(R075i).
"""

from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session

from app.modules.logistics_audit.models import (
    AuditResult,
    AuditRule,
    AuditStatus,
    ChargeLine,
    ChargeScope,
    Shipment,
    TariffBasis,
    TariffVersion,
)
from app.modules.logistics_audit.services.rates import RateOnDay, rate_for_day
from app.modules.logistics_audit.services.tariff_audit import (
    GROSZ,
    HUNDRED,
    INVOICE_CURRENCY,
    ROUNDING,
    SHOWN_PERCENT,
    money_text,
    rate_text,
    shown_text,
)
from app.modules.logistics_audit.services.tariffs import tariff_in_force
from app.modules.logistics_audit.services.tolerances import Tolerances

LINE_PRICED_CHARGES = frozenset(
    {
        # International discount card, in EUR (D31).
        "Exceeding the technical limitations",
        "Security charge",
        # Both price lists, in PLN (D34).
        "Non-standard parcel 0-31,5 kg",
        "Non-standard parcel over 31,5 kg",
        "Unsortable shipment fee",
        "Collection order",
        "Pickup order via Contact Center",
        "2nd zone delivery",
        "3rd zone delivery",
        "Wrong/no phone number to recipient",
        "Proof of delivery",
        "Weighing and weight verification fee",
    }
)
ZONE_FEE = "Zone fee"


class LineReason(StrEnum):
    OK = "ok"
    OVERCHARGE = "overcharge"
    UNDERCHARGE = "undercharge"
    # The same verdicts for a price converted from a foreign currency: the text names the rate.
    OK_CONVERTED = "ok_converted"
    OVERCHARGE_CONVERTED = "overcharge_converted"
    UNDERCHARGE_CONVERTED = "undercharge_converted"
    NO_DATE = "no_date"
    NO_SENDING_DATE = "no_sending_date"
    NO_VERSION = "no_version"
    NO_RULE = "no_rule"
    NO_RATE = "no_rate"
    NO_ZONE_TABLE = "no_zone_table"


def line_price_results(
    session: Session, shipment: Shipment, tolerances: Tolerances
) -> tuple[list[AuditResult], TariffVersion | None]:
    """A verdict on every priced line of the shipment, and the version they were checked against."""
    results = [
        _verdict(
            line,
            None,
            None,
            AuditStatus.MISSING_TARIFF,
            LineReason.NO_ZONE_TABLE,
            charge=line.charge_type,
        )
        for line in shipment.charge_lines
        if not line.is_header and line.charge_type == ZONE_FEE
    ]
    lines = [
        line
        for line in shipment.charge_lines
        if not line.is_header and line.charge_type in LINE_PRICED_CHARGES
    ]
    if not lines:
        return results, None
    day = shipment.service_date or shipment.sending_date
    version = (
        None
        if day is None
        else tariff_in_force(session, shipment.carrier, shipment.service_kind, day)
    )
    for line in lines:
        if day is None:
            results.append(_verdict(line, None, None, AuditStatus.MISSING_DATA, LineReason.NO_DATE))
        elif version is None:
            results.append(
                _verdict(
                    line,
                    None,
                    None,
                    AuditStatus.MISSING_TARIFF,
                    LineReason.NO_VERSION,
                    charge=line.charge_type,
                    service_kind=shipment.service_kind,
                    day=day.isoformat(),
                )
            )
        else:
            results.append(_priced(session, shipment, line, version, tolerances))
    return results, version


def _priced(
    session: Session,
    shipment: Shipment,
    line: ChargeLine,
    version: TariffVersion,
    tolerances: Tolerances,
) -> AuditResult:
    charge = line.charge_type
    named = {"version": version.label, "charge": charge}
    rule = next(
        (
            item
            for item in version.rules
            if item.charge_type == charge and item.basis == TariffBasis.FLAT.value
        ),
        None,
    )
    if rule is None:
        return _verdict(
            line, version, None, AuditStatus.MISSING_TARIFF, LineReason.NO_RULE, **named
        )
    # A per-parcel price on a line of the whole shipment holds every parcel.
    count = (
        shipment.parcel_count
        if rule.scope == ChargeScope.PARCEL.value and line.scope == ChargeScope.SHIPMENT.value
        else 1
    )
    price = (
        rule.list_price
        if rule.base_price is None
        else rule.base_price * (HUNDRED - rule.discount_percent) / HUNDRED
    )
    rate: RateOnDay | None = None
    converted = rule.currency != INVOICE_CURRENCY
    if converted:
        if shipment.sending_date is None:
            return _verdict(
                line, version, None, AuditStatus.MISSING_DATA, LineReason.NO_SENDING_DATE
            )
        rate = rate_for_day(session, rule.currency, shipment.sending_date)
        if rate is None:
            return _verdict(
                line,
                version,
                None,
                AuditStatus.MISSING_TARIFF,
                LineReason.NO_RATE,
                currency=rule.currency,
                day=shipment.sending_date.isoformat(),
                **named,
            )
    exact = price * count * (rate.mid if rate is not None else Decimal(1))
    expected = exact.quantize(GROSZ, rounding=ROUNDING[version.rounding])
    actual = line.amount
    difference = actual - expected
    # Either threshold flags an amount (R102), the charge's own override first (R082).
    tolerance = tolerances.for_charge(charge)
    beyond_absolute = abs(difference) > tolerance.absolute
    beyond_percent = abs(difference) * HUNDRED > tolerance.percent * expected
    if not (beyond_absolute or beyond_percent):
        status = AuditStatus.OK
        reason = LineReason.OK_CONVERTED if converted else LineReason.OK
    elif difference > 0:
        status = AuditStatus.OVERCHARGE
        reason = LineReason.OVERCHARGE_CONVERTED if converted else LineReason.OVERCHARGE
    else:
        status = AuditStatus.UNDERCHARGE
        reason = LineReason.UNDERCHARGE_CONVERTED if converted else LineReason.UNDERCHARGE
    conversion: dict[str, Any] = {}
    if rate is not None:
        assert shipment.sending_date is not None
        conversion = {
            "rate": rate_text(rate.mid),
            "table": rate.table_no,
            "rate_day": rate.effective_date.isoformat(),
            "sending_day": shipment.sending_date.isoformat(),
            # A day without a table takes the last one before it, and says so (D31).
            "rate_match": rate.match.value,
        }
    result = _verdict(
        line,
        version,
        rate,
        status,
        reason,
        **named,
        price=shown_text(price),
        currency=rule.currency,
        count=count,
        actual=money_text(actual),
        expected=money_text(expected),
        rounding=version.rounding,
        rule_row=rule.source_row,
        tolerance_percent=format(tolerance.percent.normalize(), "f"),
        tolerance_absolute=money_text(tolerance.absolute),
        tolerance_charge=tolerance.charge_type,
        difference=money_text(abs(difference)),
        percent=(
            str((abs(difference) * HUNDRED / expected).quantize(SHOWN_PERCENT)) if expected else "-"
        ),
        **conversion,
    )
    result.expected = expected
    result.actual = actual
    result.difference = difference
    return result


def _verdict(
    line: ChargeLine,
    version: TariffVersion | None,
    rate: RateOnDay | None,
    status: AuditStatus,
    reason: LineReason,
    # Positional only: the explanation's own parameters include "version", the version's label.
    /,
    **params: Any,
) -> AuditResult:
    return AuditResult(
        rule=AuditRule.LINE_PRICE.value,
        status=status.value,
        reason=reason.value,
        params=params,
        charge_line_id=line.id,
        tariff_version_id=None if version is None else version.id,
        exchange_rate_id=None if rate is None else rate.rate_id,
    )
