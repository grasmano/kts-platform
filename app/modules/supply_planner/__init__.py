"""Supply Planner, Orders and Containers (Gates 3-4).

``register`` makes the module known to the platform. For now that is its section of the settings
screen (D-63); its settings and reference-data screens arrive with WP5-WP7. The composition roots
call it; the core never imports the module (D-06). Calling it again is harmless.
"""


def register() -> None:
    from app.core.auth.permissions import SUPPLY_PLANNER_ADMIN
    from app.core.settings_store import SettingsSection, register_section

    register_section(
        SettingsSection(
            key="supply_planner",
            title_key="ui.module.supply_planner",
            permission=SUPPLY_PLANNER_ADMIN,
            key_prefix="supply_planner.",
            order=30,
            note_key="ui.settings.section_planned",
        )
    )
