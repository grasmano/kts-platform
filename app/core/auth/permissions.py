"""Permissions and role templates (SECURITY_BASELINE §5).

Permissions are ``<module>.<action>`` strings. Roles are sets of permissions, assigned per module.
The role templates are seeded by migration 0002; this module is the code-side list the route
enumerator test checks against.
"""

from typing import Final

CORE_USERS: Final = "core.users"
CORE_AUDIT_LOG: Final = "core.audit_log"
CORE_INTEGRATIONS: Final = "core.integrations"
CORE_SETTINGS: Final = "core.settings"

SUPPLY_PLANNER_VIEW: Final = "supply_planner.view"
SUPPLY_PLANNER_EDIT: Final = "supply_planner.edit"
SUPPLY_PLANNER_APPROVE: Final = "supply_planner.approve"
SUPPLY_PLANNER_ADMIN: Final = "supply_planner.admin"
SUPPLY_PLANNER_FINANCIALS: Final = "supply_planner.financials"

LOGISTICS_AUDIT_VIEW: Final = "logistics_audit.view"
LOGISTICS_AUDIT_OPERATE: Final = "logistics_audit.operate"
LOGISTICS_AUDIT_ADMIN: Final = "logistics_audit.admin"

ALL_PERMISSIONS: Final = frozenset(
    {
        CORE_USERS,
        CORE_AUDIT_LOG,
        CORE_INTEGRATIONS,
        CORE_SETTINGS,
        SUPPLY_PLANNER_VIEW,
        SUPPLY_PLANNER_EDIT,
        SUPPLY_PLANNER_APPROVE,
        SUPPLY_PLANNER_ADMIN,
        SUPPLY_PLANNER_FINANCIALS,
        LOGISTICS_AUDIT_VIEW,
        LOGISTICS_AUDIT_OPERATE,
        LOGISTICS_AUDIT_ADMIN,
    }
)

# Permissions that open the administration area of the shell.
ADMIN_AREA: Final = frozenset({CORE_USERS, CORE_AUDIT_LOG, CORE_INTEGRATIONS, CORE_SETTINGS})
