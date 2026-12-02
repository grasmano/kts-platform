"""The business rule registry (WP6 slice 11; SUP-15, D-49, D-61, Q-03…Q-07, Q-24…Q-27, Q-32,
Q-35, Q-36): ``supply_planner.admin``.

Every rule the calculation leans on is listed here with its question. Until the administrator
confirms it — naming who in KTS confirmed it and when — it is an assumption, and every result
using it carries the mark "assumption" (D-49). A rule with values (Q-32) can be changed; the value
and the status are versions, journalled, and queue a recalculation of everything.

Three classes (D-61): "confirmed" — confirmed by KTS (who and when); "manual" — chosen on purpose
by the administrator with a reason, never shown as KTS's confirmation; "assumption" — the
program's default nobody chose. Only an assumption marks results "assumption" and blocks
approval; a manual choice is shown as a manual setting (review WP6).
"""

from dataclasses import dataclass
from typing import Final

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.audit.journal import Actor
from app.core.origin import Origin
from app.modules.supply_planner.models import BusinessRule, BusinessRuleVersion
from app.modules.supply_planner.services import recalc
from app.modules.supply_planner.services.versioning import Outcome, current_version, save_version

ASSUMPTION: Final = "assumption"
CONFIRMED: Final = "confirmed"
MANUAL: Final = "manual"


@dataclass(frozen=True)
class RuleDefinition:
    code: str
    question: str
    values: tuple[str, ...]  # the first is the default (an assumption)


RULES: Final = (
    RuleDefinition("stock_basis", "Q-07", ("setting",)),
    RuleDefinition("demand_types", "Q-04", ("by_class",)),
    RuleDefinition("reserving_docs", "Q-04", ("reserve_goods",)),
    RuleDefinition("po_open_qty", "Q-05", ("ordered_minus_received",)),
    RuleDefinition("eta", "Q-06", ("row_delivery_date",)),
    RuleDefinition("moq_multiple", "Q-24", ("moq_then_multiple",)),
    RuleDefinition("warehouse_roles", "Q-03", ("planning_role",)),
    RuleDefinition("package_dimensions", "Q-27", ("dimensions_as_package",)),
    RuleDefinition("q32_e", "Q-32", ("deferred", "lost")),
    RuleDefinition("q32_f", "Q-32", ("deferred", "lost")),
    RuleDefinition("q32_order", "Q-32", ("promised_then_e_then_f",)),
    RuleDefinition("lead_time_days", "Q-26", ("factory_working_days",)),
    RuleDefinition("freight_basis", "Q-35", ("full_container_by_volume",)),
    RuleDefinition("holding_rate", "Q-36", ("set_rate",)),
    # Erply's purchasePrice carries no currency: taken as EUR until KTS confirms (D-51, D-70).
    RuleDefinition("erply_price_currency", "D-51", ("EUR",)),
)
BY_CODE: Final = {rule.code: rule for rule in RULES}

DETAIL_KEYS: Final[dict[str, tuple[str, ...]]] = {
    "supply_planner.rule_saved": ("code", "value", "status", "origin", "reason", "created"),
}


class InvalidValue(ValueError):
    """A refused value; the argument names it for the message."""


@dataclass(frozen=True)
class RuleState:
    definition: RuleDefinition
    value: str
    status: str
    version: BusinessRuleVersion | None


def current(db: Session) -> dict[str, RuleState]:
    """Every rule: its stored version or, if never saved, the default as an assumption."""
    stored = {
        code: version
        for code, version in db.execute(
            select(BusinessRule.code, BusinessRuleVersion)
            .join(BusinessRuleVersion, BusinessRuleVersion.business_rule_id == BusinessRule.id)
            .where(BusinessRuleVersion.valid_to.is_(None))
        ).all()
    }
    found = {}
    for rule in RULES:
        version = stored.get(rule.code)
        found[rule.code] = RuleState(
            rule,
            version.value if version is not None else rule.values[0],
            status_of(version),
            version,
        )
    return found


def status_of(version: BusinessRuleVersion | None) -> str:
    """The class of a stored rule (D-61). A version saved before the manual class existed holds
    "assumption" with the origin "manual": it was chosen by hand all the same, so it is read as a
    manual setting — stored history is not rewritten (review WP6 verify)."""
    if version is None:
        return ASSUMPTION
    if version.status == CONFIRMED:
        return CONFIRMED
    return MANUAL if version.origin == "manual" else version.status


def assumptions(states: dict[str, RuleState], used: list[str]) -> list[str]:
    """The rules a result used that are still assumptions: nobody confirmed or chose them."""
    return [code for code in used if code in states and states[code].status == ASSUMPTION]


def manual_choices(states: dict[str, RuleState], used: list[str]) -> list[str]:
    """The rules a result used that the administrator chose by hand (D-61: a manual setting)."""
    return [code for code in used if code in states and states[code].status == MANUAL]


def save(db: Session, actor: Actor, code: str, value: str, origin: Origin, reason: str) -> Outcome:
    """Set a rule's value; "confirmed KTS" as origin confirms it (with who and when), "manual"
    makes it a manual setting (D-61): no longer the program's assumption, never KTS's
    confirmation."""
    rule = BY_CODE.get(code)
    if rule is None:
        return "missing"
    if value not in rule.values:
        raise InvalidValue("value")
    entity = db.scalars(select(BusinessRule).where(BusinessRule.code == code)).first()
    if entity is None:
        entity = BusinessRule(code=code)
        db.add(entity)
        db.flush()
    status = CONFIRMED if origin.kind == "confirmed" else MANUAL
    outcome, _saved, _previous = save_version(
        db,
        actor,
        entity_model=BusinessRule,
        version_model=BusinessRuleVersion,
        link="business_rule_id",
        entity_id=entity.id,
        values={"value": value, "status": status},
        origin=origin,
        reason=reason,
        action="supply_planner.rule_saved",
        object_type="business_rule",
        details={"code": code, "value": value, "status": status},
    )
    if outcome == "saved":
        recalc.request(db, actor, recalc.Scope.all(), "rule")
    return outcome


def current_version_of(db: Session, code: str) -> BusinessRuleVersion | None:
    entity = db.scalars(select(BusinessRule.id).where(BusinessRule.code == code)).first()
    return (
        None
        if entity is None
        else current_version(db, BusinessRuleVersion, "business_rule_id", entity)
    )
