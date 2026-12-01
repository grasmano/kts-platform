"""Erply Classic API, read-only (Gate 2, ARCHITECTURE §6).

``register`` makes the integration known to the platform: its error codes (E3xxx), its message
catalogue (prefix ``erply.``) and its page in Integrations with the connection check used before
credentials are saved (D-64). The composition roots call it; the core never imports it (D-06).
Calling it again is harmless.
"""

from pathlib import Path
from typing import Final

CATALOG_DIR: Final = Path(__file__).resolve().parent / "i18n"


def register() -> None:
    from app.core import i18n
    from app.core.credentials.service import Integration, register_integration
    from app.core.settings_store import register_settings
    from app.integrations.erply import client, errors, schedule
    from app.integrations.erply.sync import documents, engine

    errors.register()
    i18n.register_catalog(errors.CATALOG_PREFIX, CATALOG_DIR)
    register_settings(schedule.setting_definitions())
    register_integration(
        Integration(
            key="erply",
            title_key="erply.ui.title",
            account_label_key="erply.ui.account",
            username_label_key="erply.ui.username",
            checker=client.check_connection,
            status=schedule.freshness,
            blocked=schedule.blocked,
            run_now=schedule.run_now,
            bound_account=engine.bound_account,
            problems=documents.reserve_problems,
            account_change_code=errors.ErplyError.ACCOUNT_CHANGE_REFUSED,
        )
    )
