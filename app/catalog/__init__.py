"""Shared catalogue: legal entity, products, warehouses (Gate 2, ARCHITECTURE §3).

``register`` makes the catalog's screens known to the platform: their texts, journal keys and
links in the settings sections (D-63). The composition root calls it after the modules, whose
section it links into; the core never imports the catalog (D-06). Calling it again is harmless.
"""

from pathlib import Path
from typing import Final

CATALOG_DIR: Final = Path(__file__).resolve().parent / "i18n"
PREFIX: Final = "catalog."


def register() -> None:
    from app.catalog.service import DETAIL_KEYS, MODULE
    from app.catalog.web import LEGAL_ENTITY_PATH, REFERENCE_PATH
    from app.core import i18n
    from app.core.audit import journal
    from app.core.auth.permissions import CORE_SETTINGS, SUPPLY_PLANNER_ADMIN
    from app.core.settings_store import SettingsLink, add_link

    i18n.register_catalog(PREFIX, CATALOG_DIR)
    journal.register_detail_keys(MODULE, DETAIL_KEYS)
    add_link(
        "platform",
        SettingsLink(LEGAL_ENTITY_PATH, "catalog.ui.settings.legal_entity_link", CORE_SETTINGS),
    )
    add_link(
        "supply_planner",
        SettingsLink(REFERENCE_PATH, "catalog.ui.settings.reference_link", SUPPLY_PLANNER_ADMIN),
    )
