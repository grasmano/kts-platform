"""Weight audit: the invoiced weight against the customer's own, and the technical-limit charge
against the invoiced weight (R005-R007, R059-R065, R100).

The two verdicts are kept apart on purpose (R006): the technical-limit charge can agree with the
weight DPD invoiced while that weight itself disagrees with the customer's data.

The rules run per shipment inside ``app.services.analysis.run_analysis``.

Comparisons run on exact decimals. Only what is stored or shown is rounded: stored weights to the
six decimals of a measure column, texts to what a person reads.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from typing import Any

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.importers.company_orders import implausible_measures
from app.modules.logistics_audit.importers.dpd_invoice import TECHNICAL_LIMIT_CHARGE
from app.modules.logistics_audit.models import (
    AuditResult,
    AuditRule,
    AuditStatus,
    Shipment,
    WeightProfile,
)
from app.modules.logistics_audit.services.linking import OrderMatch, ProductMatch, ShipmentLink
from app.modules.logistics_audit.services.tolerances import WeightThreshold

STORED = Decimal("0.000001")
SHOWN = Decimal("0.01")
SHOWN_PERCENT = Decimal("0.1")
HUNDRED = Decimal(100)


class WeightReason(StrEnum):
    OK = "ok"
    DISCREPANCY = "discrepancy"
    # The volumetric weight exceeded gross but not the profile's floor, so gross alone was
    # expected (R103).
    OK_BELOW_FLOOR = "ok_below_floor"
    DISCREPANCY_BELOW_FLOOR = "discrepancy_below_floor"
    NO_PROFILE = "no_profile"
    MULTI_PARCEL = "multi_parcel"
    ORDER_AMBIGUOUS = "order_ambiguous"
    ARTICLE_CONFLICT = "article_conflict"
    ARTICLE_AMBIGUOUS = "article_ambiguous"
    NO_ARTICLE = "no_article"
    NO_MASTER = "no_master"
    PRODUCT_NOT_FOUND = "product_not_found"
    NO_MEASURES = "no_measures"
    IMPLAUSIBLE_DIMENSIONS = "implausible_dimensions"
    NO_INVOICE_WEIGHT = "no_invoice_weight"


class LimitReason(StrEnum):
    CHARGED = "charged"
    NOT_CHARGED = "not_charged"
    CHARGED_WITHOUT_BASIS = "charged_without_basis"
    MISSING_CHARGE = "missing_charge"
    MULTI_PARCEL = "multi_parcel"
    NO_INVOICE_WEIGHT = "no_invoice_weight"
    NO_PROFILE = "no_profile"
    # A technical-limit charge where the profile knows no such limit, e.g. domestic (R063).
    CHARGED_WITHOUT_LIMIT = "charged_without_limit"


@dataclass(frozen=True)
class _Measures:
    gross: Decimal
    length: Decimal
    width: Decimal
    height: Decimal


def profile_for(profiles: Sequence[WeightProfile], shipment: Shipment) -> WeightProfile | None:
    """The newest profile in force on the sending date; an undated one counts as always (R008)."""
    day = shipment.sending_date or shipment.service_date
    usable = [
        item
        for item in profiles
        if item.carrier == shipment.carrier
        and item.service_kind == shipment.service_kind
        and (item.valid_from is None or (day is not None and item.valid_from <= day))
    ]
    if not usable:
        return None
    return max(usable, key=lambda item: item.valid_from or date.min)


def _result(
    rule: AuditRule,
    status: AuditStatus,
    reason: StrEnum,
    params: dict[str, Any],
    profile: WeightProfile | None,
    link: ShipmentLink | None = None,
    **values: Decimal | None,
) -> AuditResult:
    return AuditResult(
        rule=rule.value,
        status=status.value,
        reason=reason.value,
        params=params,
        weight_profile_id=profile.id if profile else None,
        order_row_id=link.order.id if link and link.order else None,
        product_id=link.product.id if link and link.product else None,
        **values,
    )


def weight_result(
    link: ShipmentLink,
    profile: WeightProfile | None,
    settings: Settings,
    thresholds: WeightThreshold,
) -> tuple[AuditResult, Decimal | None]:
    shipment = link.shipment
    evidence: dict[str, Any] = {
        "order_match": link.order_match.value,
        "article_match": link.product_match.value,
        "order_conflicts": sorted(link.order_conflicts),
    }

    def verdict(status: AuditStatus, reason: WeightReason, **params: Any) -> AuditResult:
        return _result(AuditRule.WEIGHT, status, reason, evidence | params, profile, link)

    if profile is None:
        return verdict(
            AuditStatus.MISSING_TARIFF, WeightReason.NO_PROFILE, service_kind=shipment.service_kind
        ), None
    if shipment.parcel_count > 1:
        return verdict(
            AuditStatus.UNVERIFIABLE, WeightReason.MULTI_PARCEL, parcels=shipment.parcel_count
        ), None
    if link.order_match is OrderMatch.AMBIGUOUS:
        return verdict(
            AuditStatus.UNVERIFIABLE,
            WeightReason.ORDER_AMBIGUOUS,
            reference=shipment.customer_ref,
        ), None
    blocked = _unlinked(link)
    if blocked is not None:
        status, reason, params = blocked
        return verdict(status, reason, **params), None
    measures = _measures(link)
    if measures is None:
        return verdict(
            AuditStatus.MISSING_DATA, WeightReason.NO_MEASURES, article=link.article
        ), None
    # Judged on the measures in use: the order's own box may be right where the master has a
    # typo, or repeat it (review 2B).
    if implausible_measures(
        measures.length,
        measures.width,
        measures.height,
        measures.gross,
        settings.implausible_density_kg_per_dm3,
    ):
        return verdict(
            AuditStatus.UNVERIFIABLE, WeightReason.IMPLAUSIBLE_DIMENSIONS, article=link.article
        ), None
    if shipment.dpd_weight is None:
        return verdict(AuditStatus.MISSING_DATA, WeightReason.NO_INVOICE_WEIGHT), None

    divisor = Decimal(profile.volumetric_divisor)
    volumetric = measures.length * measures.width * measures.height / divisor
    floor = profile.volumetric_min_kg
    counted = floor is None or volumetric > floor
    expected = max(measures.gross, volumetric) if counted else measures.gross
    # Named apart only where the floor changed the expected weight, so a reader sees why the
    # larger volumetric figure was left out (R103).
    below_floor = not counted and volumetric > measures.gross
    actual = shipment.dpd_weight
    difference = actual - expected
    beyond_kg = abs(difference) > thresholds.kg
    beyond_percent = abs(difference) * HUNDRED > thresholds.percent * expected
    discrepant = beyond_kg and beyond_percent
    if below_floor:
        reason = WeightReason.DISCREPANCY_BELOW_FLOOR if discrepant else WeightReason.OK_BELOW_FLOOR
    else:
        reason = WeightReason.DISCREPANCY if discrepant else WeightReason.OK
    floor_params = {"floor": _shown(floor)} if below_floor and floor is not None else {}
    result = verdict(
        AuditStatus.WEIGHT_DISCREPANCY if discrepant else AuditStatus.OK,
        reason,
        **floor_params,
        actual=_shown(actual),
        expected=_shown(expected),
        gross=_shown(measures.gross),
        volumetric=_shown(volumetric),
        divisor=profile.volumetric_divisor,
        difference=f"{_round(difference, SHOWN):+}",
        percent=(
            f"{_round(difference * HUNDRED / expected, SHOWN_PERCENT):+}" if expected else "-"
        ),
    )
    result.expected = _round(expected, STORED)
    result.actual = actual
    result.difference = _round(difference, STORED)
    return result, expected


def _unlinked(link: ShipmentLink) -> tuple[AuditStatus, WeightReason, dict[str, Any]] | None:
    """Why no product could be used, when the order alone does not carry the measures."""
    if _order_measures(link) is not None:
        return None
    match link.product_match:
        case ProductMatch.CONFLICT:
            return (
                AuditStatus.UNVERIFIABLE,
                WeightReason.ARTICLE_CONFLICT,
                {
                    "order_article": link.order.sku if link.order else None,
                    "invoice_article": link.shipment.sku_token,
                },
            )
        case ProductMatch.AMBIGUOUS:
            return (
                AuditStatus.UNVERIFIABLE,
                WeightReason.ARTICLE_AMBIGUOUS,
                {"article": link.article},
            )
        case ProductMatch.NO_ARTICLE:
            return AuditStatus.MISSING_DATA, WeightReason.NO_ARTICLE, {}
        case ProductMatch.NO_MASTER:
            return AuditStatus.MISSING_DATA, WeightReason.NO_MASTER, {}
        case ProductMatch.NOT_FOUND:
            return (
                AuditStatus.MISSING_DATA,
                WeightReason.PRODUCT_NOT_FOUND,
                {"article": link.article},
            )
    return None


def _order_measures(link: ShipmentLink) -> _Measures | None:
    order = link.order
    if order is None:
        return None
    values = (order.parcel_weight, order.length_cm, order.width_cm, order.height_cm)
    if any(value is None for value in values):
        return None
    gross, length, width, height = values
    assert gross is not None and length is not None and width is not None and height is not None
    return _Measures(gross, length, width, height)


def _measures(link: ShipmentLink) -> _Measures | None:
    """The order's own measures first, else the product master's (R059)."""
    found = _order_measures(link)
    if found is not None:
        return found
    product = link.product
    if product is None:
        return None
    values = (product.gross_weight, product.length_cm, product.width_cm, product.height_cm)
    if any(value is None for value in values):
        return None
    gross, length, width, height = values
    assert gross is not None and length is not None and width is not None and height is not None
    return _Measures(gross, length, width, height)


def limit_result(
    link: ShipmentLink, profile: WeightProfile | None, expected: Decimal | None
) -> AuditResult | None:
    """Does the technical-limit charge agree with the weight DPD itself invoiced (R061-R063)?

    The result names the same order and product as the weight result: the customer's weight
    behind ``company_weight_over_limit`` comes from them (R009).
    """
    shipment = link.shipment
    charged = any(line.charge_type == TECHNICAL_LIMIT_CHARGE for line in shipment.charge_lines)

    def verdict(status: AuditStatus, reason: LimitReason, **params: Any) -> AuditResult:
        return _result(AuditRule.TECHNICAL_LIMIT, status, reason, params, profile, link)

    if profile is None:
        return verdict(
            AuditStatus.MISSING_TARIFF, LimitReason.NO_PROFILE, service_kind=shipment.service_kind
        )
    limit = profile.parcel_limit_kg
    if limit is None:
        if not charged:
            return None
        return verdict(AuditStatus.UNVERIFIABLE, LimitReason.CHARGED_WITHOUT_LIMIT)
    if shipment.parcel_count > 1:
        return verdict(
            AuditStatus.UNVERIFIABLE,
            LimitReason.MULTI_PARCEL,
            parcels=shipment.parcel_count,
            limit=_shown(limit),
        )
    actual = shipment.dpd_weight
    if actual is None:
        return verdict(AuditStatus.MISSING_DATA, LimitReason.NO_INVOICE_WEIGHT)
    # Strictly above: 31.5 kg itself is within the limit, as the "Fuel fee 20-31,5 kg" band shows.
    due = actual > limit
    if charged and due:
        status, reason = AuditStatus.OK, LimitReason.CHARGED
    elif not charged and not due:
        status, reason = AuditStatus.OK, LimitReason.NOT_CHARGED
    elif charged:
        status, reason = AuditStatus.OVERCHARGE, LimitReason.CHARGED_WITHOUT_BASIS
    else:
        status, reason = AuditStatus.UNDERCHARGE, LimitReason.MISSING_CHARGE
    result = verdict(
        status,
        reason,
        actual=_shown(actual),
        limit=_shown(limit),
        # Would the customer's own weight have crossed the limit? Unknown without it (R006).
        company_weight_over_limit=None if expected is None else expected > limit,
    )
    result.actual = actual
    return result


def _round(value: Decimal, step: Decimal) -> Decimal:
    return value.quantize(step, rounding=ROUND_HALF_UP)


def _shown(value: Decimal) -> str:
    return str(_round(value, SHOWN))
