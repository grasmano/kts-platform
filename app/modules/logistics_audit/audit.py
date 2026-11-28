"""Action journal of the module (ported from kts-logistics-auditor ``app/audit.py``, R041-R043).

Entries go to the platform journal ``core.audit_log`` with ``module="logistics_audit"`` and the
same action names as before. The whitelist of detail keys is kept and still enforced at write
time (an unknown key is a programming error); the composition root also registers it with the
platform journal (``register``), which keeps only allowed keys.

The platform journal knows three outcomes (success, failure, denied). The module's "rejected"
(a file or a value refused) is written as "failure": no action of the module has both, so the
text stays unambiguous (``describe`` falls back to the "rejected" text).

Gone with the desktop: application start, watched folders, backup and restore.
"""

from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Final

from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.db import session_scope
from app.modules.logistics_audit.config import Language
from app.modules.logistics_audit.i18n import load_own_catalog, translate

MODULE: Final = "logistics_audit"


class AuditAction(StrEnum):
    IMPORT_ACCEPTED = "import.accepted"
    IMPORT_ORDERS_ACCEPTED = "import.orders_accepted"
    IMPORT_PENDING_REVIEW = "import.pending_review"
    IMPORT_DUPLICATE = "import.duplicate"
    IMPORT_REJECTED = "import.rejected"
    IMPORT_REVIEW_REPLACED = "import.review_replaced"
    IMPORT_REVIEW_KEPT_BOTH = "import.review_kept_both"
    IMPORT_REVIEW_REJECTED = "import.review_rejected"
    # The person chose a new version of a loaded invoice for a check (R028, owner 28.09.2026).
    IMPORT_NEW_VERSION_CHECKED = "import.new_version_checked"
    ANALYSIS_COMPLETED = "analysis.completed"
    ANALYSIS_REFERENCE_MARKED = "analysis.reference_marked"
    TARIFF_LOADED = "tariff.loaded"
    TARIFF_ACTIVATED = "tariff.activated"
    TOLERANCE_GLOBAL_CHANGED = "tolerance.global_changed"
    TOLERANCE_OVERRIDE_CHANGED = "tolerance.override_changed"
    TOLERANCE_OVERRIDE_REMOVED = "tolerance.override_removed"
    TOLERANCE_WEIGHT_CHANGED = "tolerance.weight_changed"
    RATES_LOADED = "rates.loaded"
    SURCHARGE_RATE_ADDED = "surcharge.rate_added"
    # A loaded file deleted by the person, with what went with it (R097).
    IMPORT_DELETED = "import.deleted"
    RETENTION_CHANGED = "retention.changed"
    RETENTION_CLEARED = "retention.cleared"
    # Access to personal data (SECURITY_BASELINE §11.1, audit §10.6): the shipment card shows
    # an order's postal code and references; the report carries them all.
    SHIPMENT_VIEWED = "shipment.viewed"
    REPORT_EXPORTED = "report.exported"


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    REJECTED = "rejected"


JOURNAL_OUTCOME: Final[Mapping[Outcome, journal.Outcome]] = {
    Outcome.SUCCESS: "success",
    Outcome.FAILURE: "failure",
    Outcome.REJECTED: "failure",
}

# Parameters allowed in the journal details. Technical values only: versions, counts, codes and
# identifiers. A new key is added here deliberately, after checking it cannot hold personal data.
ALLOWED_DETAIL_KEYS = frozenset(
    {
        "version",
        "count",
        "error_code",
        "shipments",
        "rows",
        "unknown_charges",
        "day",
        "orders",
        "products",
        "flagged_products",
        "skipped_rows",
        "files",
        "imported",
        "duplicates",
        "rejected",
        "left",
        "flagged",
        "rules",
        # A price-list charge name and threshold values: carrier terms, never personal data.
        "charge",
        "percent",
        "absolute",
        "kg",
        # Counts of a deletion and the retention period in days (R097).
        "analyses",
        "days",
    }
)


def record(
    session: Session,
    action: AuditAction,
    outcome: Outcome,
    actor: Actor,
    *,
    object_type: str | None = None,
    object_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    details = dict(details or {})
    unknown = details.keys() - ALLOWED_DETAIL_KEYS
    if unknown:
        raise ValueError(f"audit detail keys not allowed: {sorted(unknown)}")
    journal.write(
        session,
        actor,
        module=MODULE,
        action=action.value,
        outcome=JOURNAL_OUTCOME[outcome],
        object_type=object_type,
        object_id=object_id,
        details=details,
    )


def record_separately(
    factory: sessionmaker[Session],
    action: AuditAction,
    outcome: Outcome,
    actor: Actor,
    *,
    object_type: str | None = None,
    object_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """For a read (a GET): the entry has its own transaction, the request writes nothing."""
    with session_scope(factory) as session:
        record(
            session,
            action,
            outcome,
            actor,
            object_type=object_type,
            object_id=object_id,
            details=details,
        )


def describe(entry: AuditLog, language: Language) -> str:
    """The journal entry of a module action as a sentence, in the module's own words."""
    key = f"audit.{entry.action}.{entry.outcome}"
    if entry.outcome == "failure" and key not in load_own_catalog("ru"):
        key = f"audit.{entry.action}.rejected"  # written as "failure" (module docstring)
    details = {k: v for k, v in entry.details.items() if k in ALLOWED_DETAIL_KEYS}
    return translate(key, language, **details)


def register() -> None:
    """Make the module's detail keys known to the platform journal."""
    journal.register_detail_keys(
        MODULE, {action.value: ALLOWED_DETAIL_KEYS for action in AuditAction}
    )
