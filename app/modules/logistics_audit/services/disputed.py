"""The disputed amount of a weight discrepancy: what DPD's weight costs over the company's (R006,
R087; decision of the owner, 24.09.2026).

Only a shipment whose weight result is ``WEIGHT_DISCREPANCY`` has one, and only then is the
company's expected weight known. The base price is taken from the price list twice, at DPD's
weight and at the company's, with the same version, rate and rounding: the price check itself
judges whether DPD billed the list correctly, this rule only what the weight changes. A
technical-limit charge is disputed in full when the company's weight is within the profile's
limit. Fuel is not counted: its rates are unknown (question 6); a different fuel band at the
company's weight is shown so a person can see it.

The amount is DPD's minus the company's. Below zero, DPD charged less than the company's own
weight would cost; the discrepancy runs both ways (R100).
"""

from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session

from app.modules.logistics_audit.importers.dpd_invoice import TECHNICAL_LIMIT_CHARGE
from app.modules.logistics_audit.models import (
    AuditResult,
    AuditRule,
    AuditStatus,
    Shipment,
    TariffVersion,
    WeightProfile,
)
from app.modules.logistics_audit.services.tariff_audit import (
    NoQuote,
    Quote,
    band_text,
    money_text,
    quote,
)
from app.modules.logistics_audit.services.tariffs import tariff_in_force

# The invoice names the fuel band a parcel falls in (D32): up to 20 kg, up to 31.5 kg, above.
FUEL_BANDS = (
    (Decimal(20), "Fuel fee 0-20 kg"),
    (Decimal("31.5"), "Fuel fee 20-31,5 kg"),
    (None, "Fuel fee over 31,5 kg"),
)


class DisputedReason(StrEnum):
    DISPUTED = "disputed"
    SAME_BAND = "same_band"
    NO_DATE = "no_date"
    NO_VERSION = "no_version"
    # The list gives no price at one of the two weights; the reasons are the price check's own.
    NO_RULE = "no_rule"
    NO_COUNTRY = "no_country"
    NO_INVOICE_WEIGHT = "no_invoice_weight"
    OUT_OF_BANDS = "out_of_bands"
    NO_SENDING_DATE = "no_sending_date"
    NO_RATE = "no_rate"


def disputed_result(
    session: Session,
    shipment: Shipment,
    weight: AuditResult,
    company_weight: Decimal | None,
    profile: WeightProfile | None,
) -> tuple[AuditResult | None, TariffVersion | None]:
    """The disputed amount of the shipment, or None when its weight is not in discrepancy."""
    if weight.status != AuditStatus.WEIGHT_DISCREPANCY.value or company_weight is None:
        return None, None
    charge = next(line.charge_type for line in shipment.charge_lines if line.is_header)
    day = shipment.service_date or shipment.sending_date
    if day is None:
        return _verdict(AuditStatus.MISSING_DATA, DisputedReason.NO_DATE, None, None), None
    version = tariff_in_force(session, shipment.carrier, shipment.service_kind, day)
    if version is None:
        return _verdict(
            AuditStatus.MISSING_TARIFF,
            DisputedReason.NO_VERSION,
            None,
            None,
            service_kind=shipment.service_kind,
            day=day.isoformat(),
        ), None
    at_dpd = quote(session, shipment, version, charge, shipment.dpd_weight)
    at_company = quote(session, shipment, version, charge, company_weight)
    for side, found in (("dpd", at_dpd), ("company", at_company)):
        if isinstance(found, NoQuote):
            return _verdict(
                found.status,
                DisputedReason(found.reason.value),
                version,
                None,
                at=side,
                **found.params,
            ), version
    assert not isinstance(at_dpd, NoQuote) and not isinstance(at_company, NoQuote)
    assert shipment.dpd_weight is not None

    limit_charged = sum(
        (
            line.amount
            for line in shipment.charge_lines
            if line.charge_type == TECHNICAL_LIMIT_CHARGE
        ),
        Decimal(0),
    )
    limit = None if profile is None else profile.parcel_limit_kg
    limit_disputed = limit_charged if limit is not None and company_weight <= limit else Decimal(0)
    actual = at_dpd.expected + limit_charged
    expected = at_company.expected + limit_charged - limit_disputed
    difference = actual - expected
    reason = DisputedReason.SAME_BAND if difference == 0 else DisputedReason.DISPUTED
    fuel: dict[str, Any] = {}
    invoiced_fuel = next(
        (
            line.charge_type
            for line in shipment.charge_lines
            if line.charge_type.startswith("Fuel fee")
        ),
        None,
    )
    company_fuel = _fuel_band(company_weight)
    if invoiced_fuel is not None and invoiced_fuel != company_fuel:
        fuel = {"fuel_dpd": invoiced_fuel, "fuel_company": company_fuel}
    result = _verdict(
        AuditStatus.WEIGHT_DISCREPANCY,
        reason,
        version,
        at_dpd,
        version=version.label,
        charge=charge,
        dpd_weight=money_text(shipment.dpd_weight),
        company_weight=money_text(company_weight),
        base_dpd=money_text(at_dpd.expected),
        base_company=money_text(at_company.expected),
        band_dpd=band_text(at_dpd.rule),
        band_company=band_text(at_company.rule),
        limit=money_text(limit_disputed),
        disputed=money_text(difference),
        **fuel,
    )
    result.actual = actual
    result.expected = expected
    result.difference = difference
    return result, version


def _fuel_band(weight: Decimal) -> str:
    for upper, name in FUEL_BANDS:
        if upper is None or weight <= upper:
            return name
    raise AssertionError("the last fuel band is open")


def _verdict(
    status: AuditStatus,
    reason: DisputedReason,
    version: TariffVersion | None,
    priced: Quote | None,
    # Positional only: the explanation's own parameters include "version", the version's label.
    /,
    **params: Any,
) -> AuditResult:
    rate = None if priced is None else priced.rate
    return AuditResult(
        rule=AuditRule.DISPUTED.value,
        status=status.value,
        reason=reason.value,
        params=params,
        tariff_version_id=None if version is None else version.id,
        exchange_rate_id=None if rate is None else rate.rate_id,
    )
