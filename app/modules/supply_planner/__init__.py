"""Supply Planner, Orders and Containers (Gates 3-4).

``register`` makes the module known to the platform: its section of the settings screen (D-63)
with the reference screens of WP5, its texts and journal keys. The composition roots call it; the
core never imports the module (D-06). Calling it again is harmless.
"""

from pathlib import Path
from typing import Final

CATALOG_DIR: Final = Path(__file__).resolve().parent / "i18n"
PREFIX: Final = "supply_planner."
REFERENCE_PATH: Final = "/supply-planner/admin/reference"
# The catalog's screen of warehouses and document types, administered with the module (D-62).
CATALOG_REFERENCE_PATH: Final = "/catalog/reference"


def register() -> None:
    from app.core import i18n
    from app.core.audit import journal
    from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN
    from app.core.settings_store import SettingsLink, SettingsSection, register_section
    from app.modules.supply_planner.services.reference import DETAIL_KEYS, MODULE

    i18n.register_catalog(PREFIX, CATALOG_DIR)
    journal.register_detail_keys(MODULE, DETAIL_KEYS)
    register_section(
        SettingsSection(
            key="supply_planner",
            title_key="ui.module.supply_planner",
            permission=SUPPLY_PLANNER_ADMIN,
            key_prefix="supply_planner.",
            order=30,
            links=(
                SettingsLink(
                    REFERENCE_PATH,
                    "supply_planner.ui.settings.reference_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
                SettingsLink(
                    CATALOG_REFERENCE_PATH,
                    "catalog.ui.settings.reference_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
            ),
        )
    )
