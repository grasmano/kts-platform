"""The module's section of the platform settings screen (D-63).

The module's settings (thresholds, exceptions, the loaded files and their retention) are a page
of the platform's settings (owner, UAT of Gate 5: every setting in the settings, none in the
module's own screens). The operator reaches it too: the loaded files are deleted there (Operator
in web/api.py); the thresholds and the retention stay the administrator's (Administrator).
"""

from typing import Final

from app.core.auth.permissions import LOGISTICS_AUDIT_ADMIN, LOGISTICS_AUDIT_OPERATE
from app.core.settings_store import SettingsLink, SettingsSection, register_section

# The module's settings page (web/page.py).
SETTINGS_PATH: Final = "/logistics-audit/settings"


def register() -> None:
    register_section(
        SettingsSection(
            key="logistics_audit",
            title_key="ui.module.logistics_audit",
            permission=LOGISTICS_AUDIT_ADMIN,
            key_prefix="logistics_audit.",
            order=40,
            links=(
                SettingsLink(
                    SETTINGS_PATH,
                    "logistics_audit.ui.settings.platform_link",
                    LOGISTICS_AUDIT_OPERATE,
                ),
            ),
        )
    )
