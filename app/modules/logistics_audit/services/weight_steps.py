"""How our weight of a shipment was reached, step by step, for the card (R114, R118).

Nothing is reckoned here: every figure comes from the weight and technical-limit verdicts the
analysis saved, and the box from the order or product the weight verdict names. A step is a key
of the ``ui.steps`` texts, its figures and whether it shows what is wrong; the screen words it in
the reader's language.
"""

from typing import Any, Literal

from sqlalchemy.orm import Session

from app.modules.logistics_audit.models import AuditResult, OrderRow, Product
from app.modules.logistics_audit.services.weight_audit import LimitReason, WeightReason

BoxSource = Literal["order", "product"]

# Every step the card may show; each has a ``ui.steps.<key>`` text in every catalogue.
STEP_KEYS = frozenset(
    {
        "box_order",
        "box_product",
        "volumetric",
        "gross",
        "expected",
        "expected_below_floor",
        "dpd_discrepancy",
        "dpd_ok",
        "limit_dpd_over",
        "limit_dpd_under",
        "limit_ours_over",
        "limit_ours_under",
        "conclusion_founded",
        "conclusion_doubtful",
        "conclusion_unfounded",
        "conclusion_weight_discrepancy",
        "conclusion_weight_ok",
    }
)

# Limit verdicts of a single parcel with a limit to cross: DPD's weight is over it or not.
_DPD_OVER = {LimitReason.CHARGED.value, LimitReason.MISSING_CHARGE.value}
_DPD_UNDER = {LimitReason.NOT_CHARGED.value, LimitReason.CHARGED_WITHOUT_BASIS.value}
_CHARGED = {LimitReason.CHARGED.value, LimitReason.CHARGED_WITHOUT_BASIS.value}
_DISCREPANT = {WeightReason.DISCREPANCY.value, WeightReason.DISCREPANCY_BELOW_FLOOR.value}


def limit_conclusion(limit: AuditResult | None) -> str:
    """Is a technical-limit charge well founded by our weight (R112)? One answer for the
    "Technical limit" tab and the card."""
    if limit is None:
        return "no_data"
    if limit.reason == LimitReason.MULTI_PARCEL:
        return "unverifiable"
    if limit.reason == LimitReason.CHARGED_WITHOUT_BASIS:
        return "unfounded"
    over = limit.params.get("company_weight_over_limit")
    if over is None:
        return "no_data"
    return "founded" if over else "doubtful"


def measured_box(
    session: Session, weight: AuditResult | None
) -> tuple[BoxSource, OrderRow | Product] | None:
    """The box our weight was reckoned on: the order's when it has gross and all three sides,
    else the product master's — the rule of the weight audit (``weight_audit._measures``)."""
    if weight is None:
        return None
    if weight.order_row_id is not None:
        found = session.get(OrderRow, weight.order_row_id)
        if found is not None and None not in (
            found.parcel_weight,
            found.length_cm,
            found.width_cm,
            found.height_cm,
        ):
            return "order", found
    if weight.product_id is not None:
        product = session.get(Product, weight.product_id)
        if product is not None and None not in (
            product.gross_weight,
            product.length_cm,
            product.width_cm,
            product.height_cm,
        ):
            return "product", product
    return None


def box_sides(box: OrderRow | Product) -> list[str]:
    sides = (box.length_cm, box.width_cm, box.height_cm)
    return [format(side.normalize(), "f") for side in sides if side is not None]


def weight_steps(
    session: Session, weight: AuditResult | None, limit: AuditResult | None
) -> list[dict[str, Any]] | None:
    """The steps from the box to the conclusion; ``None`` when our weight was not reckoned."""
    if weight is None or "expected" not in weight.params:
        return None
    found = measured_box(session, weight)
    if found is None:
        return None
    source, box = found
    params = weight.params
    length, width, height = box_sides(box)
    sides = {"length": length, "width": width, "height": height}
    discrepant = weight.reason in _DISCREPANT
    expected = (
        _step("expected_below_floor", {"expected": params["expected"], "floor": params["floor"]})
        if "floor" in params
        else _step("expected", {"expected": params["expected"]})
    )
    steps = [
        _step(f"box_{source}", sides),
        _step(
            "volumetric",
            sides | {"divisor": params["divisor"], "volumetric": params["volumetric"]},
        ),
        _step("gross", {"gross": params["gross"]}),
        expected,
        _step(
            "dpd_discrepancy" if discrepant else "dpd_ok",
            {
                "actual": params["actual"],
                "difference": params["difference"],
                "percent": params["percent"],
            },
            problem=discrepant,
        ),
    ]
    if limit is not None and limit.reason in _DPD_OVER | _DPD_UNDER:
        conclusion = limit_conclusion(limit)
        dpd_over = limit.reason in _DPD_OVER
        ours_over = limit.params.get("company_weight_over_limit") is True
        steps += [
            _step(
                "limit_dpd_over" if dpd_over else "limit_dpd_under",
                {"limit": limit.params["limit"], "actual": params["actual"]},
                problem=conclusion == "unfounded",
            ),
            _step(
                "limit_ours_over" if ours_over else "limit_ours_under",
                {"limit": limit.params["limit"], "expected": params["expected"]},
                problem=conclusion == "doubtful",
            ),
        ]
        # A charge there: the conclusion is on the charge; none, on the weight alone.
        if limit.reason in _CHARGED:
            steps.append(
                _step(f"conclusion_{conclusion}", problem=conclusion in ("unfounded", "doubtful"))
            )
            return steps
    steps.append(
        _step("conclusion_weight_discrepancy", problem=True)
        if discrepant
        else _step("conclusion_weight_ok")
    )
    return steps


def _step(
    key: str, params: dict[str, Any] | None = None, *, problem: bool = False
) -> dict[str, Any]:
    assert key in STEP_KEYS, key
    return {"key": key, "params": params or {}, "problem": problem}
