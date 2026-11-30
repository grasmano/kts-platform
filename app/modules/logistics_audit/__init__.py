"""Logistics Invoice Audit, ported from kts-logistics-auditor (Gate 1, WP3).

``register`` makes the module known to the platform: its error codes (E2xxx), its message
catalogue (prefix ``logistics_audit.``), the detail keys of its journal actions and its section of
the settings screen. The
composition roots (``app.main``, ``app.worker``) call it; the core never imports the module
(D-06). Calling it again is harmless.
"""


def register() -> None:
    from app.modules.logistics_audit import audit, errors, i18n, settings_section

    errors.register()
    i18n.register()
    audit.register()
    settings_section.register()
