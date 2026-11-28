"""Base-price audit: the invoiced header price against the price list in force (R066, R068,
R074i, R077, R079, R080, R102).

The price is looked up by the weight DPD itself invoiced: this checks DPD's arithmetic, while
the weight audit separately asks whether that weight is right (R006). The expected amount is
worked out from base price and discount and rounded by the version's own policy, never taken
from the printed list price, which may round the other way (D28). A source that prints no base
price, as the international discount card, leaves only its price after discount to go by.

International prices are per destination country and in EUR. They are converted at the NBP
table-A mid rate of the sending day (D31) while the version is chosen by the service day (R068);
the result points at the rate it used (R009). A price in a foreign currency is rounded once,
after conversion: on the real invoice that reproduces 139 of 140 international prices (D33).

Nothing is guessed: no version on the day, no price for the charge or the country, a weight
outside every band or no rate for the sending day each give ``MISSING_TARIFF`` with the reason
(R080).
"""

from dataclasses import dataclass
from decimal import ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP, ROUND_UP, Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy.orm import Session

from app.modules.logistics_audit.models import (
    AuditResult,
    AuditRule,
    AuditStatus,
    Shipment,
    TariffBasis,
    TariffRounding,
    TariffRule,
    TariffVersion,
)
from app.modules.logistics_audit.services.rates import RateOnDay, rate_for_day
from app.modules.logistics_audit.services.tariffs import tariff_in_force
from app.modules.logistics_audit.services.tolerances import Tolerances

# The invoice has no currency column; every amount is in PLN (D04).
INVOICE_CURRENCY = "PLN"
GROSZ = Decimal("0.01")
SHOWN_PERCENT = Decimal("0.1")
# NBP prints mid rates with four decimals.
SHOWN_RATE = Decimal("0.0001")
HUNDRED = Decimal(100)

ROUNDING = {
    TariffRounding.HALF_UP.value: ROUND_HALF_UP,
    TariffRounding.HALF_EVEN.value: ROUND_HALF_EVEN,
    TariffRounding.DOWN.value: ROUND_DOWN,
    TariffRounding.UP.value: ROUND_UP,
}


class PriceReason(StrEnum):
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
    NO_COUNTRY = "no_country"
    OUT_OF_BANDS = "out_of_bands"
    NO_RATE = "no_rate"
    # Written before exchange rates existed; kept so those saved results still read.
    FOREIGN_CURRENCY = "foreign_currency"
    MULTI_PARCEL = "multi_parcel"
    NO_INVOICE_WEIGHT = "no_invoice_weight"


def base_price_result(
    session: Session, shipment: Shipment, tolerances: Tolerances
) -> tuple[AuditResult, TariffVersion | None]:
    """The verdict on the header price, and the version it was checked against, if any."""
    charge = next(line.charge_type for line in shipment.charge_lines if line.is_header)
    version: TariffVersion | None = None
    rate: RateOnDay | None = None

    def verdict(status: AuditStatus, reason: PriceReason, **params: Any) -> AuditResult:
        return AuditResult(
            rule=AuditRule.BASE_PRICE.value,
            status=status.value,
            reason=reason.value,
            params=params,
            tariff_version_id=version.id if version else None,
            exchange_rate_id=rate.rate_id if rate else None,
        )

    if shipment.parcel_count > 1:
        # Bands price each parcel by its own weight, and the invoice gives only the total.
        return verdict(
            AuditStatus.UNVERIFIABLE, PriceReason.MULTI_PARCEL, parcels=shipment.parcel_count
        ), None
    day = shipment.service_date or shipment.sending_date
    if day is None:
        return verdict(AuditStatus.MISSING_DATA, PriceReason.NO_DATE), None
    version = tariff_in_force(session, shipment.carrier, shipment.service_kind, day)
    if version is None:
        return verdict(
            AuditStatus.MISSING_TARIFF,
            PriceReason.NO_VERSION,
            service_kind=shipment.service_kind,
            day=day.isoformat(),
        ), None
    named = {"version": version.label, "charge": charge}
    weight = shipment.dpd_weight
    found = quote(session, shipment, version, charge, weight)
    if isinstance(found, NoQuote):
        return verdict(found.status, found.reason, **found.params), version
    rule, price, rate, expected = found.rule, found.price, found.rate, found.expected
    converted = rate is not None
    actual = shipment.header_price
    difference = actual - expected
    # Either threshold flags a price (R102): a tariff is exact, so a large percentage alone would
    # hide a real overcharge on an expensive line.
    tolerance = tolerances.for_charge(charge)
    beyond_absolute = abs(difference) > tolerance.absolute
    beyond_percent = abs(difference) * HUNDRED > tolerance.percent * expected
    if not (beyond_absolute or beyond_percent):
        status = AuditStatus.OK
        reason = PriceReason.OK_CONVERTED if converted else PriceReason.OK
    elif difference > 0:
        status = AuditStatus.OVERCHARGE
        reason = PriceReason.OVERCHARGE_CONVERTED if converted else PriceReason.OVERCHARGE
    else:
        status = AuditStatus.UNDERCHARGE
        reason = PriceReason.UNDERCHARGE_CONVERTED if converted else PriceReason.UNDERCHARGE
    conversion: dict[str, Any] = {}
    if rate is not None:
        assert shipment.sending_date is not None
        conversion = {
            "price": shown_text(price),
            "currency": rule.currency,
            "country": rule.country or "-",
            "rate": rate_text(rate.mid),
            "table": rate.table_no,
            "rate_day": rate.effective_date.isoformat(),
            "sending_day": shipment.sending_date.isoformat(),
            # A day without a table takes the last one before it, and says so (D31).
            "rate_match": rate.match.value,
        }
    result = verdict(
        status,
        reason,
        **named,
        actual=money_text(actual),
        expected=money_text(expected),
        weight="-" if weight is None else money_text(weight),
        band=_band_text(rule),
        base="-" if rule.base_price is None else money_text(rule.base_price),
        discount=_plain(rule.discount_percent),
        rounding=version.rounding,
        rule_row=rule.source_row,
        # The thresholds that decided, and whose they were: an override's charge or None for
        # the global one (R082).
        tolerance_percent=_plain(tolerance.percent),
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
    return result, version


@dataclass(frozen=True)
class Quote:
    """What the list asks for a charge at a weight: the rule, its price in the list's currency,
    the rate it was converted at and the amount in PLN, rounded by the version's policy."""

    rule: TariffRule
    price: Decimal
    rate: RateOnDay | None
    expected: Decimal


@dataclass(frozen=True)
class NoQuote:
    """Why the list gives no price: a status, its reason and the reason's parameters."""

    status: AuditStatus
    reason: PriceReason
    params: dict[str, Any]


def quote(
    session: Session,
    shipment: Shipment,
    version: TariffVersion,
    charge: str,
    weight: Decimal | None,
) -> Quote | NoQuote:
    """The list price of ``charge`` for this shipment at ``weight``, converted to PLN at the
    sending day's rate where the list is in a foreign currency (D31).

    The weight is a parameter, not always DPD's own: the disputed amount prices the same
    shipment at the company's weight too (R006).
    """
    named = {"version": version.label, "charge": charge}
    rules = [rule for rule in version.rules if rule.charge_type == charge]
    if not rules:
        return NoQuote(AuditStatus.MISSING_TARIFF, PriceReason.NO_RULE, named)
    if any(rule.country is not None for rule in rules):
        country = shipment.destination_country
        rules = [rule for rule in rules if rule.country == country]
        if not rules:
            return NoQuote(
                AuditStatus.MISSING_TARIFF,
                PriceReason.NO_COUNTRY,
                {"country": country or "-", **named},
            )
    if rules[0].basis == TariffBasis.WEIGHT_BAND.value:
        if weight is None:
            return NoQuote(AuditStatus.MISSING_DATA, PriceReason.NO_INVOICE_WEIGHT, {})
        band = _band(rules, weight)
        if band is None:
            return NoQuote(
                AuditStatus.MISSING_TARIFF,
                PriceReason.OUT_OF_BANDS,
                {"weight": money_text(weight), **named},
            )
        rule = band
    else:
        rule = rules[0]
    # The price in the list's own currency: from base and discount where a base is printed.
    price = (
        rule.list_price
        if rule.base_price is None
        else rule.base_price * (HUNDRED - rule.discount_percent) / HUNDRED
    )
    rate: RateOnDay | None = None
    if rule.currency != INVOICE_CURRENCY:
        if shipment.sending_date is None:
            return NoQuote(AuditStatus.MISSING_DATA, PriceReason.NO_SENDING_DATE, {})
        rate = rate_for_day(session, rule.currency, shipment.sending_date)
        if rate is None:
            return NoQuote(
                AuditStatus.MISSING_TARIFF,
                PriceReason.NO_RATE,
                {
                    "currency": rule.currency,
                    "day": shipment.sending_date.isoformat(),
                    **named,
                },
            )
    in_pln = price * rate.mid if rate is not None else price
    expected = in_pln.quantize(GROSZ, rounding=ROUNDING[version.rounding])
    return Quote(rule=rule, price=price, rate=rate, expected=expected)


def band_text(rule: TariffRule) -> str:
    return _band_text(rule)


def _band(rules: list[TariffRule], weight: Decimal) -> TariffRule | None:
    """The band holding ``weight``: lower bound excluded, upper bound included; a band without
    an upper bound holds everything above its lower one."""
    for rule in rules:
        assert rule.weight_from is not None
        if rule.weight_from < weight and (rule.weight_to is None or weight <= rule.weight_to):
            return rule
    return None


def _band_text(rule: TariffRule) -> str:
    if rule.weight_from is None:
        return "-"
    if rule.weight_to is None:
        return f"{_plain(rule.weight_from)}+"
    return f"{_plain(rule.weight_from)}–{_plain(rule.weight_to)}"  # noqa: RUF001


def money_text(value: Decimal) -> str:
    return str(value.quantize(GROSZ, rounding=ROUND_HALF_UP))


def rate_text(value: Decimal) -> str:
    """Four decimals as NBP prints them, more only when the rate has them."""
    normal = value.normalize()
    exponent = normal.as_tuple().exponent
    if isinstance(exponent, int) and exponent >= -4:
        return str(value.quantize(SHOWN_RATE))
    return format(normal, "f")


def shown_text(value: Decimal) -> str:
    """At least the two decimals of money, more only when the value has them."""
    normal = value.normalize()
    exponent = normal.as_tuple().exponent
    if isinstance(exponent, int) and exponent > -2:
        return str(value.quantize(GROSZ))
    return format(normal, "f")


def _plain(value: Decimal) -> str:
    """A stored measure without its trailing zeros: 10.000000 reads as 10, 31.500000 as 31.5."""
    return format(value.normalize(), "f")
