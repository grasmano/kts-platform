"""The settings screen in sections with their own permissions (D-63, P03)."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core import settings_store
from app.core.audit.models import AuditLog, SettingVersion
from app.core.settings_store import SettingDefinition, SettingsLink, SettingsSection
from tests.integration.conftest import csrf_from, make_person, post_form, sign_in

pytestmark = pytest.mark.db


def denials(engine: Engine) -> list[AuditLog]:
    with Session(engine) as db:
        return list(
            db.scalars(select(AuditLog).where(AuditLog.action == "auth.access_denied")).all()
        )


def test_each_person_sees_only_the_sections_they_may_act_in(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    # The settings screen opens the first section the person may act in (owner, UAT of Gate 5:
    # an overview was a needless step); the others are tabs.
    opened = client.get("/admin/settings", follow_redirects=False)
    assert opened.status_code == 303 and opened.headers["location"] == "/admin/settings/platform"
    page = client.get("/admin/settings/platform").text
    for section in ("platform", "integrations", "security"):
        assert f'href="/admin/settings/{section}"' in page
    # The core administrator has no business permissions, so no module sections.
    assert 'href="/admin/settings/supply_planner"' not in page
    assert 'href="/admin/settings/logistics_audit"' not in page
    assert 'action="/admin/settings/core.default_language"' in page
    # The sections are the side menu of the settings pages (owner, UAT of Gate 5).
    side = page[page.index('<nav class="card side-menu"') :]
    side = side[: side.index("</nav>")]
    assert 'active" href="/admin/settings/platform" aria-current="page"' in side
    assert 'href="/admin/settings/security"' in side
    security = client.get("/admin/settings/security").text
    assert 'href="/admin/users"' in security and 'href="/admin/audit"' in security
    assert 'href="/admin/errors"' in client.get("/admin/settings/integrations").text
    assert client.get("/admin/settings/supply_planner").status_code == 403
    assert client.get("/admin/settings/nothing").status_code == 404


def test_a_module_administrator_reaches_the_module_section_only(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "la_admin", ("logistics_audit.admin",))
    sign_in(client, person)
    home = client.get("/").text
    assert 'href="/admin/settings"' in home
    # The module's section, its only one, holds one page: the settings open on that page.
    page = client.get("/admin/settings")
    assert page.status_code == 200 and str(page.url).endswith("/logistics-audit/settings")
    assert 'href="/admin/settings/logistics_audit"' in page.text  # the side menu
    assert 'href="/admin/settings/platform"' not in page.text
    assert "core.default_language" not in page.text
    # Another section's page is refused by the server, not just left out of the menu.
    assert client.get("/admin/settings/platform").status_code == 403
    # A change of a platform setting is refused by the server, not just hidden.
    refused = client.post(
        "/admin/settings/core.default_language",
        data={"value": "en", "csrf_token": csrf_from(page.text)},
    )
    assert refused.status_code == 403
    with Session(engine) as db:
        assert db.scalars(select(SettingVersion)).all() == []
    assert [d.details["permission"] for d in denials(engine)] == [
        "core.settings",
        "core.settings",
    ]


def test_the_planner_section_links_its_reference_screens(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    """WP5: the section links the warehouse and document type screen (D-63, D-69); the note
    "arrives with the module" is gone with the first link."""
    person = make_person(engine, app, "sp_admin", ("supply_planner.admin",))
    sign_in(client, person)
    page = client.get("/admin/settings/supply_planner").text
    assert 'id="section-supply_planner"' in page
    assert 'href="/catalog/reference"' in page
    assert "Настройки модуля появятся вместе с модулем." not in page
    assert 'href="/catalog/legal-entity"' not in page  # core.settings only
    assert 'id="section-logistics_audit"' not in page


def test_without_any_section_the_screen_is_refused_and_journalled(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "viewer", ("supply_planner.viewer", "logistics_audit.viewer"))
    sign_in(client, person)
    assert 'href="/admin/settings"' not in client.get("/").text
    assert client.get("/admin/settings").status_code == 403
    assert client.get("/admin/settings/supply_planner").status_code == 403
    token = csrf_from(client.get("/account").text)
    refused = client.post(
        "/admin/settings/core.default_language", data={"value": "en", "csrf_token": token}
    )
    assert refused.status_code == 403
    assert [d.details["permission"] for d in denials(engine)] == ["settings"] * 3


def test_a_section_registered_by_a_module_works_without_core_changes(
    engine: Engine, app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P03: a fictional module registers its section and a whole-number setting."""
    monkeypatch.setattr(settings_store, "SECTIONS", dict(settings_store.SECTIONS))
    monkeypatch.setattr(settings_store, "DEFINITIONS", dict(settings_store.DEFINITIONS))
    settings_store.register_section(
        SettingsSection(
            key="demo",
            title_key="ui.module.supply_planner",
            permission="supply_planner.edit",
            key_prefix="demo.",
            order=50,
            links=(SettingsLink("/demo/factories", "ui.admin.users", "supply_planner.edit"),),
        )
    )
    settings_store.register_settings(
        [
            SettingDefinition(
                key="demo.weeks",
                title_key="ui.settings.core.default_language",
                default=4,
                section="demo",
                integer=True,
                minimum=1,
                maximum=52,
            )
        ]
    )
    person = make_person(engine, app, "editor", ("supply_planner.editor",))
    sign_in(client, person)
    page = client.get("/admin/settings/demo").text
    assert 'id="section-demo"' in page and 'href="/demo/factories"' in page
    assert 'id="section-platform"' not in page
    demo = client.get("/admin/settings/demo").text
    assert 'action="/admin/settings/demo.weeks"' in demo
    post_form(client, "/admin/settings", "/admin/settings/demo.weeks", {"value": "13"})
    bad = post_form(client, "/admin/settings", "/admin/settings/demo.weeks", {"value": "53"})
    assert bad.status_code == 422
    with Session(engine) as db:
        assert [v.value for v in db.scalars(select(SettingVersion)).all()] == [13]
        assert settings_store.current(db, "demo.weeks") == 13
    # The editor may not change the platform's settings.
    refused = post_form(
        client, "/admin/settings", "/admin/settings/core.default_language", {"value": "en"}
    )
    assert refused.status_code == 403


def test_users_journal_and_errors_live_in_the_settings_not_the_main_menu(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    """Owner, UAT of Gate 5: the main menu was overloaded. Users and the journal are links of the
    security section, the technical errors of the integrations section; their pages mark the
    settings in the menu and lead back through their section."""
    sign_in(client, make_person(engine, app, "admin", ("core.admin",)))
    home = client.get("/").text
    header = home[home.index("<header") : home.index("</header>")]
    assert 'href="/admin/settings"' in header
    for page in ("/admin/users", "/admin/audit", "/admin/errors"):
        assert f'href="{page}"' not in header
    for page, section in (
        ("/admin/users", "security"),
        ("/admin/audit", "security"),
        ("/admin/errors", "integrations"),
    ):
        text = client.get(page).text
        header = text[text.index("<header") : text.index("</header>")]
        assert 'btn-primary" href="/admin/settings" aria-current="page"' in header
        side = text[text.index('<nav class="card side-menu"') :]
        side = side[: side.index("</nav>")]
        assert f'active" href="/admin/settings/{section}" aria-current="page"' in side
    assert 'href="/admin/users"' in client.get("/admin/settings/security").text
    assert 'href="/admin/errors"' in client.get("/admin/settings/integrations").text


def test_a_journal_reader_alone_reaches_the_journal_through_the_settings(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "auditor", ("core.auditor",)))
    assert 'href="/admin/settings"' in client.get("/").text
    # The journal is the reader's one screen of the section: the section opens it directly.
    opened = client.get("/admin/settings/security", follow_redirects=False)
    assert opened.status_code == 303 and opened.headers["location"] == "/admin/audit"
    assert client.get("/admin/settings").status_code == 200
