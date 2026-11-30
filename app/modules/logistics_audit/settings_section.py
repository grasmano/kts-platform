"""The module's section of the platform settings screen (D-63).

The module's settings (thresholds, exceptions, uploaded files) live on its own page, in the
settings tab; the platform section links there for whoever administers the module.
"""

from typing import Final

from app.core.auth.permissions import LOGISTICS_AUDIT_ADMIN
from app.core.settings_store import SettingsLink, SettingsSection, register_section

# The module page with its settings tab open (web/page.py serves the page at PAGE_PATH).
SETTINGS_PATH: Final = "/logistics-audit/#settings"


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
                    LOGISTICS_AUDIT_ADMIN,
                ),
            ),
        )
    )
