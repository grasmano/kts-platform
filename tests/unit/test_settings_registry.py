"""Settings sections and definitions are registered by the core and by modules (D-63, P03)."""

from collections.abc import Iterator

import pytest

# The composition root registers the modules' sections into the application registry, once and
# before any test copies the registry.
import app.main  # noqa: F401
from app.core import settings_store
from app.core.settings_store import (
    InvalidSettingValue,
    SettingDefinition,
    SettingsLink,
    SettingsSection,
)

DEMO = SettingsSection(
    key="demo",
    title_key="ui.module.supply_planner",
    permission="supply_planner.edit",
    key_prefix="demo.",
    order=50,
    links=(SettingsLink("/demo/factories", "ui.module.supply_planner", "supply_planner.view"),),
)


@pytest.fixture(autouse=True)
def own_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Each test works on a copy: the registry of the application stays as it was."""
    monkeypatch.setattr(settings_store, "SECTIONS", dict(settings_store.SECTIONS))
    monkeypatch.setattr(settings_store, "DEFINITIONS", dict(settings_store.DEFINITIONS))
    yield


def test_the_core_registers_its_sections_with_their_permissions() -> None:
    sections = settings_store.SECTIONS
    assert sections["platform"].permission == "core.settings"
    assert sections["integrations"].permission == "core.integrations"
    assert sections["security"].permission is None
    assert {link.permission for link in sections["security"].links} == {
        "core.users",
        "core.audit_log",
    }
    assert settings_store.definition("core.default_language").section == "platform"


def test_the_application_has_the_sections_of_its_modules() -> None:
    sections = settings_store.SECTIONS
    assert sections["logistics_audit"].permission == "logistics_audit.admin"
    # The module's settings page; the operator reaches it too (owner, UAT of Gate 5).
    assert sections["logistics_audit"].links[0].path == "/logistics-audit/settings"
    assert sections["logistics_audit"].links[0].permission == "logistics_audit.operate"
    assert sections["supply_planner"].permission == "supply_planner.admin"
    assert {
        "core.settings",
        "core.integrations",
        "core.users",
        "core.audit_log",
        "logistics_audit.admin",
        "supply_planner.admin",
    } <= settings_store.area_permissions()
    assert "supply_planner.view" not in settings_store.area_permissions()


def test_the_settings_link_of_the_audit_module_points_at_its_page() -> None:
    from app.modules.logistics_audit.settings_section import SETTINGS_PATH
    from app.modules.logistics_audit.web.page import SETTINGS_PAGE_PATH

    assert SETTINGS_PATH == SETTINGS_PAGE_PATH


def test_a_module_adds_its_section_and_settings_without_changing_the_core() -> None:
    settings_store.register_section(DEMO)
    settings_store.register_section(DEMO)  # again: harmless
    item = SettingDefinition(
        key="demo.weeks",
        title_key="x",
        default=4,
        section="demo",
        integer=True,
        minimum=1,
        maximum=52,
        recalculates=True,
    )
    settings_store.register_settings([item, item])
    assert settings_store.change_permission(item) == "supply_planner.edit"
    assert {"supply_planner.edit", "supply_planner.view"} <= settings_store.area_permissions()


def test_a_section_registered_differently_or_with_an_unknown_permission_is_refused() -> None:
    settings_store.register_section(DEMO)
    with pytest.raises(ValueError, match="differently"):
        settings_store.register_section(
            SettingsSection("demo", "x", "supply_planner.admin", "demo.", 50)
        )
    with pytest.raises(ValueError, match="unknown permission"):
        settings_store.register_section(SettingsSection("other", "x", "other.admin", "other.", 60))
    with pytest.raises(ValueError, match="dot"):
        settings_store.register_section(SettingsSection("other", "x", None, "other", 60))


def test_a_setting_outside_its_section_or_in_a_links_only_section_is_refused() -> None:
    settings_store.register_section(DEMO)
    with pytest.raises(ValueError, match="must start with"):
        settings_store.register_settings(
            [SettingDefinition(key="core.weeks", title_key="x", default=1, section="demo")]
        )
    with pytest.raises(ValueError, match="unknown section"):
        settings_store.register_settings(
            [SettingDefinition(key="nope.x", title_key="x", default=1, section="nope")]
        )
    with pytest.raises(ValueError, match="has no settings"):
        settings_store.register_settings(
            [SettingDefinition(key="security.x", title_key="x", default=1, section="security")]
        )
    settings_store.register_settings(
        [SettingDefinition(key="demo.x", title_key="x", default=1, section="demo")]
    )
    with pytest.raises(ValueError, match="differently"):
        settings_store.register_settings(
            [SettingDefinition(key="demo.x", title_key="x", default=2, section="demo")]
        )


def test_a_link_added_later_joins_its_section_once() -> None:
    link = SettingsLink(
        "/admin/integrations/erply", "ui.settings.section.integrations", "core.integrations"
    )
    settings_store.add_link("integrations", link)
    settings_store.add_link("integrations", link)
    assert settings_store.SECTIONS["integrations"].links.count(link) == 1
    with pytest.raises(ValueError, match="unknown permission"):
        settings_store.add_link("integrations", SettingsLink("/x", "x", "nobody.admin"))


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("1", 1), (" 52 ", 52), ("07", 7)],
)
def test_a_whole_number_setting_accepts_numbers_within_its_bounds(raw: str, expected: int) -> None:
    item = SettingDefinition(
        key="demo.n", title_key="x", default=1, integer=True, minimum=1, maximum=52
    )
    assert settings_store.validate(item, raw) == expected


@pytest.mark.parametrize(
    "raw", ["0", "53", "-1", "--1", "-", "1.5", "x", "", "１", "9" * 13, "+5", " - 1"]
)
def test_a_whole_number_setting_refuses_anything_else(raw: str) -> None:
    item = SettingDefinition(
        key="demo.n", title_key="x", default=1, integer=True, minimum=1, maximum=52
    )
    with pytest.raises(InvalidSettingValue):
        settings_store.validate(item, raw)
