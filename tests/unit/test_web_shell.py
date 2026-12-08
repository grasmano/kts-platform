"""Shell pages, health endpoints and error responses (no database needed)."""

import json
import re
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine

from app.core.web.routes import STATIC_DIR
from app.main import create_app
from tests.conftest import TEST_ORIGIN, test_settings

# An address nothing listens on: the shell must work and readiness must say "not ready".
UNREACHABLE_URL = "postgresql+psycopg://nobody:nothing@127.0.0.1:9/none?connect_timeout=1"


@pytest.fixture
def app() -> FastAPI:
    settings = test_settings(database_url=SecretStr(UNREACHABLE_URL))
    return create_app(settings, create_engine(UNREACHABLE_URL, pool_pre_ping=False))


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app, base_url=TEST_ORIGIN, raise_server_exceptions=False) as test_client:
        yield test_client


def test_home_without_sign_in_redirects_to_login(client: TestClient) -> None:
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_renders_in_russian_by_default(client: TestClient) -> None:
    response = client.get("/login")
    assert response.status_code == 200
    assert '<html lang="ru"' in response.text
    assert "Платформа KTS" in response.text
    assert response.headers["cache-control"] == "no-store"


def test_language_cookie_switches_to_english(client: TestClient) -> None:
    client.cookies.set("lang", "en")
    response = client.get("/login")
    assert '<html lang="en"' in response.text
    assert "KTS Platform" in response.text


def test_login_page_shows_no_navigation(client: TestClient) -> None:
    html = client.get("/login").text
    assert "/admin/" not in html and 'aria-disabled="true"' not in html


@pytest.mark.parametrize("keys", [None, SecretStr(""), SecretStr("  ")])
def test_app_refuses_to_start_without_totp_keys(keys: SecretStr | None) -> None:
    settings = test_settings(database_url=SecretStr(UNREACHABLE_URL), totp_keys=keys)
    with pytest.raises(RuntimeError, match="KTS_TOTP_KEYS"):
        create_app(settings, create_engine(UNREACHABLE_URL, pool_pre_ping=False))


def test_page_has_no_inline_script_or_handlers(client: TestClient) -> None:
    # CSP allows scripts from 'self' only (SECURITY_BASELINE §7, §13): every script is a file,
    # data for scripts goes through data-* attributes.
    html = client.get("/login").text
    scripts = re.findall(r"<script([^>]*)>(.*?)</script>", html, flags=re.S)
    # theme-init.js, Bootstrap's own bundle (menus of the Tabler shell), app.js, forms.js
    assert len(scripts) == 4
    for attrs, body in scripts:
        assert "src=" in attrs and not body.strip()
    assert not re.search(r"\son[a-z]+=", html)
    assert "style=" not in html


def test_script_text_is_a_safely_quoted_data_attribute(client: TestClient) -> None:
    html = client.get("/login").text
    found = re.search(r"<body data-ui-text='([^']*)'>", html)
    assert found is not None
    value = found.group(1)
    assert "<" not in value and ">" not in value and "&" not in value.replace("&#34;", "")
    texts = json.loads(value)
    assert texts["ui.theme.dark"] == "Тёмная тема"


FORBIDDEN_JS = re.compile(
    r"\binnerHTML\b|\bouterHTML\b|\beval\s*\(|\bnew\s+Function\b|\bdocument\.write"
)


@pytest.mark.parametrize(
    "sample",
    [
        "node.innerHTML = value;",
        "node.outerHTML = value;",
        "eval(code);",
        "var f = new Function('a', 'return a');",
        "document.write(x);",
    ],
)
def test_forbidden_js_pattern_catches_each_api(sample: str) -> None:
    assert FORBIDDEN_JS.search(sample)


def test_forbidden_js_pattern_allows_safe_code() -> None:
    assert not FORBIDDEN_JS.search("node.textContent = value; evaluate(x); FunctionName();")


def test_scripts_avoid_dangerous_dom_apis() -> None:
    # SECURITY_BASELINE §7: no innerHTML, eval, new Function, document.write in page scripts.
    forbidden = FORBIDDEN_JS
    own_scripts = [p for p in (STATIC_DIR / "js").glob("*.js")]
    assert own_scripts
    for script in own_scripts:
        assert not forbidden.search(script.read_text(encoding="utf-8")), script.name


def test_static_assets_are_served(client: TestClient) -> None:
    for path in (
        "/static/js/app.js",
        "/static/js/forms.js",
        "/static/js/theme-init.js",
        "/static/css/tokens.css",
        "/static/vendor/tabler/css/tabler.min.css",
        "/static/vendor/bootstrap/js/bootstrap.bundle.min.js",
    ):
        assert client.get(path).status_code == 200, path
    assert (STATIC_DIR / "vendor" / "bootstrap" / "LICENSE").is_file()
    assert (STATIC_DIR / "vendor" / "tabler" / "LICENSE").is_file()


def test_healthz_reports_only_status(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_without_database_is_not_ready(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready"}


def test_api_documentation_is_closed(client: TestClient) -> None:
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404, path


def test_unknown_path_gives_catalogued_error(client: TestClient) -> None:
    client.cookies.set("lang", "en")
    response = client.get("/no-such-page")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "E1002"
    assert error["message"] == "The requested item was not found."


def test_wrong_method_gives_catalogued_error(client: TestClient) -> None:
    response = client.post("/healthz")
    assert response.status_code == 405
    assert response.json()["error"]["code"] == "E1005"
    assert response.headers["allow"] == "GET"


def test_unexpected_error_hides_details(app: FastAPI, client: TestClient) -> None:
    @app.get("/boom")
    def boom() -> None:
        raise RuntimeError("secret detail jane@example.com")

    response = client.get("/boom")
    assert response.status_code == 500
    body = response.text
    assert "secret detail" not in body and "jane@example.com" not in body
    assert response.json()["error"]["code"] == "E1000"
