"""The shell of the main screen: header, backend indicator, language and theme (R048, R051, R053).

The page works without the internet: Bootstrap 5.3 is a file in the project, under its own MIT
licence (owner, 25.09.2026). The texts the page's script shows come from the message catalogue,
rendered into the page in the reader's language (R047).
"""

import html
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Language
from app.core.i18n import translate
from app.modules.logistics_audit.models import AuditRule, AuditStatus, ServiceKind

PROJECT_ROOT = Path(__file__).resolve().parents[3]
VENDOR = PROJECT_ROOT / "app" / "core" / "web" / "static" / "vendor" / "bootstrap"
# The platform page gives the scripts their texts in data-ui-text (no inline script).
UI_TEXT = re.compile(r"<body data-ui-text='([^']*)'>")


def ui_text(page: str) -> dict[str, str]:
    found = UI_TEXT.search(page)
    assert found is not None
    texts: dict[str, str] = json.loads(html.unescape(found.group(1)))
    return texts


def test_page_needs_no_internet(client: TestClient) -> None:
    page = client.get("/logistics-audit/").text
    assert re.findall(r'(?:src|href)="(?:https?:)?//', page) == []
    # The shell's look (Tabler over Bootstrap 5.3) and Bootstrap's script, once, from the shell.
    for asset in ("tabler/css/tabler.min.css", "bootstrap/js/bootstrap.bundle.min.js"):
        assert page.count(f"/static/vendor/{asset}") == 1
        assert client.get(f"/static/vendor/{asset}").status_code == 200


def test_bootstrap_keeps_its_own_licence() -> None:
    licence = (VENDOR / "LICENSE").read_text(encoding="utf-8")
    assert licence.startswith("The MIT License (MIT)")
    assert "The Bootstrap Authors" in licence


def test_r053_header_shows_the_backend_indicator(client: TestClient) -> None:
    page = client.get("/logistics-audit/").text
    assert 'id="backend-status"' in page
    assert "/static/js/app.js" in page
    assert client.get("/static/js/app.js").status_code == 200


def test_r048_language_switch_offers_both_languages(client: TestClient) -> None:
    page = client.get("/logistics-audit/", headers={"Accept-Language": "en"}).text
    assert 'data-lang="ru"' in page
    assert 'data-lang="en"' in page
    assert re.search(r'data-lang="en"[^>]*aria-current="true"', page)


@pytest.mark.parametrize(
    ("cookie", "header", "expected"),
    [("en", "ru-RU", "en"), ("ru", "en-US", "ru"), ("de", "en-US", "en"), ("", "ru", "ru")],
)
def test_r048_chosen_language_is_remembered_and_rules_the_api(
    client: TestClient, cookie: str, header: str, expected: str
) -> None:
    """The switch stores the choice in a cookie; an unknown value falls back to the browser."""
    client.cookies.set("lang", cookie)
    page = client.get("/logistics-audit/", headers={"Accept-Language": header}).text
    assert f'<html lang="{expected}"' in page
    error = client.get(
        "/api/logistics-audit/analyses/999", headers={"Accept-Language": header}
    ).json()["error"]
    # The platform's own text for E1002.
    language: Language = "en" if expected == "en" else "ru"
    assert error["message"] == translate("error.E1002.message", language)


def test_r051_theme_switch_is_on_the_page_and_remembered(client: TestClient) -> None:
    page = client.get("/logistics-audit/").text
    assert 'id="theme-toggle"' in page
    # The stored choice is applied in the head, before the body is drawn: no flash of light.
    # The platform does it with its own script file (no inline script under its CSP).
    head = page.split("</head>", 1)[0]
    assert '<script src="/static/js/theme-init.js"></script>' in head
    assert "data-bs-theme" in head


def test_r087_page_has_the_places_of_the_analysis_screen(client: TestClient) -> None:
    page = client.get("/logistics-audit/").text
    # The settings are a page of the platform settings (owner, UAT of Gate 5), not a tab here.
    assert 'id="tab-settings"' not in page and 'id="settings-view"' not in page
    settings = client.get("/logistics-audit/settings").text
    for place in ("settings-view", "tol-percent", "tol-absolute", "tol-save", "overrides"):
        assert f'id="{place}"' in settings
    for place in ("ovr-charge", "ovr-add", "rt-days", "loaded-files"):
        assert f'id="{place}"' in settings
    for place in (
        "screen-alert",
        "tab-check",
        "tab-history",
        "history-view",
        "result",
        "export-link",
        "analysis-select",
        "analysis-empty",
        "summary",
        "groups",
        "shipment-card",
        "shipment-card-title",
        "shipment-card-body",
    ):
        assert f'id="{place}"' in page
    assert "/logistics-audit/static/js/screen.js" in page
    assert client.get("/logistics-audit/static/js/screen.js").status_code == 200


@pytest.mark.parametrize("language", ["ru", "en"])
def test_r007_every_status_check_and_kind_has_a_name_on_the_screen(
    client: TestClient, language: str
) -> None:
    texts = ui_text(client.get("/logistics-audit/", headers={"Accept-Language": language}).text)
    wanted = [
        *(f"ui.status.{item.value}" for item in AuditStatus),
        *(f"ui.rule.{item.value}" for item in AuditRule),
        *(f"ui.kind.{item.value}" for item in ServiceKind),
    ]
    assert [key for key in wanted if key not in texts] == []


def test_r108_page_has_the_places_of_the_check(client: TestClient) -> None:
    page = client.get("/logistics-audit/").text
    for place in (
        "check-view",
        "drop-zone",
        "choose-files",
        "file-input",
        "loading-files",
        "rejected-files",
        "invoice-files",
        "order-files",
        "order-days",
        "check-button",
        "check-hint",
        "check-message",
    ):
        assert f'id="{place}"' in page
    # Files first, the check after them; the result below (owner, 28.09.2026).
    order = [page.index(f'id="{place}"') for place in ("drop-zone", "check-button", "result")]
    assert order == sorted(order)
    # The history is not open, and no result is shown, when the page opens (R108).
    assert re.search(r'<section id="history-view"[^>]*\bhidden\b', page)
    assert re.search(r'<section id="result"[^>]*\bhidden\b', page)
    assert "/logistics-audit/static/js/check.js" in page
    assert client.get("/logistics-audit/static/js/check.js").status_code == 200


def test_r037_opening_the_page_writes_no_false_warnings(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """Templates for the script keep their {placeholders}: the script fills them, not the page."""
    with caplog.at_level("WARNING", logger="app.i18n"):
        page = client.get("/logistics-audit/").text
    assert [record.getMessage() for record in caplog.records] == []
    assert "{shipments}" in ui_text(page)["ui.analysis.option"]


def test_r047_texts_for_the_script_come_from_the_catalogue(client: TestClient) -> None:
    ru = ui_text(client.get("/logistics-audit/", headers={"Accept-Language": "ru"}).text)
    en = ui_text(client.get("/logistics-audit/", headers={"Accept-Language": "en"}).text)
    assert set(ru) == set(en)
    assert {"ui.backend.ok", "ui.backend.down", "ui.backend.unreachable"} <= set(ru)
    for key in ru:
        assert ru[key] != key
        assert ru[key] != en[key]


def test_r116_the_check_is_a_column_beside_the_result_and_the_header_stays(
    client: TestClient,
) -> None:
    """Files on the left, the result on the right; the header stays when scrolling (R116, R117)."""
    page = client.get("/logistics-audit/").text
    assert re.search(r'<header class="[^"]*\bsticky-top\b', page)
    assert re.search(r'<aside id="check-view"', page)
    layout = page[page.index('id="layout"') :]
    assert layout.index('id="check-view"') < layout.index('id="result"')
    # The settings are laid out as cards (R117), on their own page now.
    settings = client.get("/logistics-audit/settings").text
    settings = settings[settings.index('id="settings-view"') :]
    assert settings.count('class="card') >= 2


@pytest.mark.parametrize(
    "asset", ["js/screen.js", "js/check.js", "js/settings.js", "css/logistics-audit.css"]
)
def test_r125_the_browser_never_runs_yesterdays_file(client: TestClient, asset: str) -> None:
    """After an update the browser must not run yesterday's script beside today's page (the
    owner saw the old one after a change of language, 30.09.2026). Static files are served with
    ``no-cache`` and an ETag, as the shell's (SECURITY_BASELINE §7): the browser asks every time
    and downloads only a changed file."""
    response = client.get(f"/logistics-audit/static/{asset}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-cache"
    again = client.get(
        f"/logistics-audit/static/{asset}", headers={"If-None-Match": response.headers["etag"]}
    )
    assert again.status_code == 304
