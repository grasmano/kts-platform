"""Supply Planner, Orders and Containers (Gates 3-4).

``register`` makes the module known to the platform: its section of the settings screen (D-63)
with the reference screens of WP5 and WP6, its texts and journal keys. The composition roots call
it; the core never imports the module (D-06). Calling it again is harmless.
"""

from pathlib import Path
from typing import Final

CATALOG_DIR: Final = Path(__file__).resolve().parent / "i18n"
PREFIX: Final = "supply_planner."
REFERENCE_PATH: Final = "/supply-planner/admin/reference"
LOGISTICS_PATH: Final = "/supply-planner/admin/logistics"
SKUS_PATH: Final = "/supply-planner/admin/skus"
RATES_PATH: Final = "/supply-planner/admin/rates"
# The catalog's screen of warehouses and document types, administered with the module (D-62).
CATALOG_REFERENCE_PATH: Final = "/catalog/reference"
DATA_QUALITY_PATH: Final = "/supply-planner/data-quality"


def register() -> None:
    from app.core import i18n
    from app.core.audit import journal
    from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN
    from app.core.settings_store import (
        SettingsLink,
        SettingsSection,
        register_section,
        register_settings,
    )
    from app.modules.supply_planner.services import (
        demand,
        forecast,
        logistics,
        needs,
        orders,
        plan,
        rates,
        rules,
        sku,
        supply,
    )
    from app.modules.supply_planner.services import run as planning_run
    from app.modules.supply_planner.services.reference import DETAIL_KEYS, MODULE

    i18n.register_catalog(PREFIX, CATALOG_DIR)
    journal.register_detail_keys(MODULE, DETAIL_KEYS)
    journal.register_detail_keys(MODULE, logistics.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, sku.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, rates.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, demand.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, plan.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, forecast.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, needs.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, orders.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, supply.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, rules.DETAIL_KEYS)
    journal.register_detail_keys(MODULE, planning_run.DETAIL_KEYS)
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
                    LOGISTICS_PATH,
                    "supply_planner.ui.settings.logistics_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
                SettingsLink(
                    SKUS_PATH,
                    "supply_planner.ui.settings.skus_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
                # Financial: the screen also needs supply_planner.financials.
                SettingsLink(
                    RATES_PATH,
                    "supply_planner.ui.settings.rates_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
                SettingsLink(
                    "/supply-planner/admin/rules",
                    "supply_planner.ui.settings.rules_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
                SettingsLink(
                    CATALOG_REFERENCE_PATH,
                    "catalog.ui.settings.reference_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
                # Linked for the administrator only: a link's permission opens the settings
                # screen (D-63), which a viewer must not reach. Viewers reach the screen from
                # the module's navigation (web/planning.py).
                SettingsLink(
                    DATA_QUALITY_PATH,
                    "supply_planner.ui.settings.data_quality_link",
                    SUPPLY_PLANNER_ADMIN,
                ),
            ),
        )
    )
    register_settings(sku.setting_definitions())
