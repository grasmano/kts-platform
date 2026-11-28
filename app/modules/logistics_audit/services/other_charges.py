"""A verdict on every invoice line no price check covers (R013, R080, R005).

The base price, the surcharges (``surcharges``), the fixed fees and the zone fee
(``line_price``) each judge their own lines. What is left has no rule to be priced by, and must
not pass silently:

- a charge the catalogue does not know is ``UNKNOWN_CHARGE`` (R013);
- additional protection is priced by the parcel's declared value, which neither the invoice nor
  the order files hold; its Polish name is the same service;
- the additional payment for domestic services depends on the share of the declared volume that
  was shipped, which the files do not hold either;
- any other known charge has no price rule in the loaded price lists.

The last three are ``MISSING_TARIFF``: DPD has a rule, the project does not (R080). Every line of
an audited shipment but its header thus ends with exactly one line verdict.
"""

from enum import StrEnum

from app.modules.logistics_audit.models import AuditResult, AuditRule, AuditStatus, Shipment
from app.modules.logistics_audit.services.line_price import LINE_PRICED_CHARGES, ZONE_FEE
from app.modules.logistics_audit.services.surcharges import SURCHARGE_CHARGES

COVERED_CHARGES = SURCHARGE_CHARGES | LINE_PRICED_CHARGES | {ZONE_FEE}
PROTECTION = "Additional protection"
# The same service under another name, as invoices write it in Polish.
SYNONYMS = {"Dodatkowa ochrona ubezpieczeniowa (5 000 zł - 20 000 zł)": PROTECTION}
VOLUME_PAYMENT = "Additional payment for Domestic services"


class OtherReason(StrEnum):
    UNKNOWN_CHARGE = "unknown_charge"
    DECLARED_VALUE = "declared_value"
    SHIPPED_VOLUME = "shipped_volume"
    NO_PRICE_RULE = "no_price_rule"


def other_charge_results(shipment: Shipment) -> list[AuditResult]:
    """A verdict on every line of the shipment that no other rule judges."""
    results = []
    for line in shipment.charge_lines:
        if line.is_header or line.charge_type in COVERED_CHARGES:
            continue
        charge = line.charge_type
        service = SYNONYMS.get(charge, charge)
        params = {"charge": charge} if service == charge else {"charge": charge, "service": service}
        if not line.is_known:
            status, reason = AuditStatus.UNKNOWN_CHARGE, OtherReason.UNKNOWN_CHARGE
        elif service == PROTECTION:
            status, reason = AuditStatus.MISSING_TARIFF, OtherReason.DECLARED_VALUE
        elif service == VOLUME_PAYMENT:
            status, reason = AuditStatus.MISSING_TARIFF, OtherReason.SHIPPED_VOLUME
        else:
            status, reason = AuditStatus.MISSING_TARIFF, OtherReason.NO_PRICE_RULE
        results.append(
            AuditResult(
                rule=AuditRule.OTHER_CHARGE.value,
                status=status.value,
                reason=reason.value,
                params=params,
                charge_line_id=line.id,
            )
        )
    return results
