"""Writing to the action journal (SECURITY_BASELINE §11.1).

- ``details`` keeps only keys allowed for the action (key whitelist, as in the audit module of
  kts-logistics-auditor); other keys are dropped and counted.
- Financial values are never written: for a key in ``FINANCIAL_KEYS`` the journal records only
  that the field changed. Reading prices stays behind ``*.financials`` (S06).
- ``actor_login`` is the login at the time of the event (D-54).
- A denial (403) is written in its own transaction: the request's own work is rolled back.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.core.db import session_scope
from app.core.types import utc_now

Outcome = Literal["success", "failure", "denied"]

# Allowed detail keys per action. Values must be technical or non-personal.
DETAIL_KEYS: Final[dict[str, frozenset[str]]] = {
    "auth.login": frozenset({"reason", "method"}),
    "auth.logout": frozenset(),
    "auth.locked": frozenset({"until"}),
    "auth.mfa": frozenset({"reason", "method"}),
    "auth.mfa_enrolled": frozenset({"method"}),
    "auth.recovery_codes_issued": frozenset({"count"}),
    "auth.password_changed": frozenset({"method", "reason"}),
    "auth.token_issued": frozenset({"kind", "reason", "expires_at"}),
    "auth.token_used": frozenset({"kind", "reason", "step"}),
    "auth.session_ended": frozenset({"scope", "count"}),
    "auth.access_denied": frozenset({"permission", "path_template", "method", "reason"}),
    "auth.csrf_failed": frozenset({"path_template", "method", "reason"}),
    "auth.rate_limited": frozenset({"scope"}),
    "users.created": frozenset({"roles"}),
    "users.updated": frozenset({"changed", "before", "after"}),
    "users.roles_changed": frozenset({"before", "after"}),
    "users.unlocked": frozenset(),
    "settings.changed": frozenset({"key", "before", "after", "comment"}),
    "audit.exported": frozenset({"rows", "filters"}),
    "core.mfa_secrets_checked": frozenset({"ok", "failed"}),
    "core.mfa_reset_all": frozenset({"count"}),
    # Integration credentials (D-64): never a value, not even the account or the user name.
    "integrations.credentials_changed": frozenset(
        {"integration", "version", "account_changed", "username_changed", "previous_mark", "code"}
    ),
    "integrations.credentials_removed": frozenset({"integration", "version"}),
    "integrations.rights_marked": frozenset({"integration", "version", "before", "after"}),
    "integrations.sync_requested": frozenset({"integration", "dataset", "job_id"}),
    "core.integration_secrets_checked": frozenset({"ok", "failed"}),
    "core.integration_secrets_rotated": frozenset({"rotated", "current"}),
}

# Allowed detail keys of module actions, per (module, action). Registered by the composition
# root (``app.main``): the core imports no module (D-06).
_MODULE_DETAIL_KEYS: dict[tuple[str, str], frozenset[str]] = {}


def register_detail_keys(module: str, actions: Mapping[str, Iterable[str]]) -> None:
    if module == "core":
        raise ValueError("core actions are defined in DETAIL_KEYS")
    for action, keys in actions.items():
        allowed = frozenset(keys)
        known = _MODULE_DETAIL_KEYS.get((module, action))
        if known is not None and known != allowed:
            raise ValueError(f"{module}:{action} is already registered differently")
        _MODULE_DETAIL_KEYS[(module, action)] = allowed


def allowed_keys(module: str, action: str) -> frozenset[str]:
    if module == "core":
        return DETAIL_KEYS.get(action, frozenset())
    return _MODULE_DETAIL_KEYS.get((module, action), frozenset())


# Keys whose values are money or prices: only the fact of a change is journalled.
FINANCIAL_KEYS: Final = frozenset(
    {"purchase_price", "fifo_cost", "unit_cost", "amount", "total", "price", "cost"}
)


@dataclass(frozen=True)
class Actor:
    user_id: int | None
    login: str
    ip: str | None = None
    request_id: str | None = None


SYSTEM_ACTOR: Final = Actor(user_id=None, login="system")


def _clean(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(k): ("changed" if str(k) in FINANCIAL_KEYS else _clean(v)) for k, v in value.items()
        }
    if isinstance(value, list | tuple):
        return [_clean(v) for v in value]
    if isinstance(value, str):
        return value[:256]
    if value is None or isinstance(value, bool | int):
        return value
    return str(value)[:256]


def filter_details(
    action: str, details: Mapping[str, Any] | None, module: str = "core"
) -> dict[str, Any]:
    allowed = allowed_keys(module, action)
    kept: dict[str, Any] = {}
    dropped = 0
    for key, value in (details or {}).items():
        if key not in allowed:
            dropped += 1
            continue
        kept[key] = "changed" if key in FINANCIAL_KEYS else _clean(value)
    if dropped:
        kept["dropped_keys"] = dropped
    return kept


def write(
    session: Session,
    actor: Actor,
    *,
    module: str,
    action: str,
    outcome: Outcome = "success",
    object_type: str | None = None,
    object_id: str | int | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    session.add(
        AuditLog(
            occurred_at=utc_now(),
            actor_user_id=actor.user_id,
            actor_login=actor.login[:72],
            module=module,
            action=action,
            object_type=object_type,
            object_id=None if object_id is None else str(object_id)[:64],
            outcome=outcome,
            ip=actor.ip,
            request_id=actor.request_id,
            details=filter_details(action, details, module),
        )
    )


def write_separately(
    factory: sessionmaker[Session],
    actor: Actor,
    *,
    module: str,
    action: str,
    outcome: Outcome,
    object_type: str | None = None,
    object_id: str | int | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    """For events whose request is rolled back or must not write (a GET): denials, CSRF
    failures, rate limits, opening a link that no longer works."""
    with session_scope(factory) as session:
        write(
            session,
            actor,
            module=module,
            action=action,
            outcome=outcome,
            object_type=object_type,
            object_id=object_id,
            details=details,
        )
