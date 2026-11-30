"""Route access rules, CSRF, headers, body limit, XSS and SQL injection (S01, S05, S06, S10)."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.audit.models import AuditLog
from app.core.auth.permissions import ALL_PERMISSIONS
from tests.conftest import TEST_ORIGIN
from tests.integration.conftest import csrf_from, make_person, other_client, post_form, sign_in

pytestmark = pytest.mark.db

PUBLIC = {
    ("GET", "/login"),
    ("POST", "/login"),
    ("GET", "/access/{token}"),
    ("POST", "/access/{token}"),
    ("GET", "/healthz"),
    ("GET", "/readyz"),
}


@dataclass(frozen=True)
class Endpoint:
    """One method of one route as the application serves it: the full path and the effective
    dependencies, including those added by ``include_router``."""

    path: str
    dependant: Dependant


# Routes that are not API routes (static files only); anything else fails the enumerator.
NON_API_ROUTES = {"/static", "/logistics-audit/static"}
# Routes the enumerator must find; an empty or partial walk would make every check vacuous.
KNOWN = {
    ("POST", "/login"),
    ("POST", "/login/mfa"),
    ("POST", "/access/{token}"),
    ("POST", "/account/mfa/enroll"),
    ("POST", "/admin/users/{user_id}/roles"),
    ("POST", "/admin/audit/export"),
    ("GET", "/admin/users"),
    ("POST", "/admin/integrations/{key}/credentials"),
    # Logistics Invoice Audit (WP3): its page, a read, the upload and a settings change.
    ("GET", "/logistics-audit/"),
    ("GET", "/api/logistics-audit/analyses/{run_id}/shipments/{shipment_id}"),
    ("POST", "/api/logistics-audit/imports"),
    ("PUT", "/api/logistics-audit/settings/retention"),
}


def dependency_calls(route: Endpoint) -> list[Callable[..., Any]]:
    found: list[Callable[..., Any]] = []
    stack = list(route.dependant.dependencies)
    while stack:
        dep = stack.pop()
        if dep.call is not None:
            found.append(dep.call)
        stack.extend(dep.dependencies)
    return found


def app_routes(app: FastAPI) -> list[tuple[str, Endpoint]]:
    """Every served route. FastAPI keeps included routers as wrappers in ``app.routes``, so the
    walk goes through ``iter_route_contexts``, which resolves prefixes and router dependencies."""
    found: list[tuple[str, Endpoint]] = []
    for context in iter_route_contexts(app.routes):
        if not isinstance(context.original_route, APIRoute):
            assert context.path in NON_API_ROUTES, f"unexpected non-API route {context.path}"
            continue
        dependant = context.dependant
        assert context.path is not None and dependant is not None
        for method in context.methods or ():
            found.append((method, Endpoint(context.path, dependant)))
    return found


# --- S01 enumerator


def test_the_enumerator_sees_every_route(app: FastAPI) -> None:
    seen = {(method, route.path) for method, route in app_routes(app)}
    assert KNOWN <= seen, KNOWN - seen
    assert PUBLIC <= seen, PUBLIC - seen
    assert len(seen) >= 30


def test_the_ip_quota_is_reserved_before_the_session_is_read(app: FastAPI) -> None:
    """The quota takes its own pool connection: it must run before the dependency that loads
    the session holds the request's one (no request waits for a second connection)."""
    guarded = set()
    for method, route in app_routes(app):
        calls = [d.call for d in route.dependant.dependencies]
        quota = [i for i, c in enumerate(calls) if getattr(c, "kts_ip_quota", False)]
        if not quota:
            continue
        guarded.add((method, route.path))
        reads = [i for i, c in enumerate(calls) if getattr(c, "kts_access", "public") != "public"]
        assert not reads or quota[0] < reads[0], f"{method} {route.path}"
    assert guarded == {
        ("POST", "/login"),
        ("POST", "/login/mfa"),
        ("POST", "/access/{token}"),
        ("POST", "/account/mfa/enroll"),
        ("POST", "/account/password"),
        ("POST", "/account/mfa/reenroll"),
        ("POST", "/account/mfa/codes"),
        ("POST", "/admin/integrations/{key}/credentials"),
        ("POST", "/admin/integrations/{key}/mark"),
        ("POST", "/admin/integrations/{key}/remove"),
    }


def test_every_route_declares_its_access(app: FastAPI) -> None:
    for method, route in app_routes(app):
        markers: list[str] = [
            str(m) for c in dependency_calls(route) if (m := getattr(c, "kts_access", None))
        ]
        assert len(markers) == 1, f"{method} {route.path}: access markers {markers}"
        marker = markers[0]
        if (method, route.path) in PUBLIC:
            assert marker == "public", f"{method} {route.path}"
        else:
            assert marker != "public", f"{method} {route.path} is public but not listed"
        if marker.startswith("permission:"):
            assert marker.split(":", 1)[1] in ALL_PERMISSIONS
        if marker.startswith("any:"):
            # Areas opened by any of several permissions (D-63): only the settings screen.
            assert marker == "any:settings", f"{method} {route.path}"
            assert route.path.startswith("/admin/settings"), f"{method} {route.path}"


def test_writes_need_csrf_and_reads_do_not_write(app: FastAPI) -> None:
    for method, route in app_routes(app):
        writes = any(getattr(c, "kts_write", False) for c in dependency_calls(route))
        if method in {"GET", "HEAD", "OPTIONS"}:
            assert not writes, f"{method} {route.path} must not change anything"
        else:
            assert writes, f"{method} {route.path} has no CSRF protection"


def test_every_non_public_route_refuses_anonymous_access(app: FastAPI, client: TestClient) -> None:
    for method, route in app_routes(app):
        if (method, route.path) in PUBLIC:
            continue
        path = route.path.replace("{user_id}", "1").replace("{key}", "core.default_language")
        page = client.get("/login")
        response = client.request(
            method, path, data={"csrf_token": csrf_from(page.text)}, follow_redirects=False
        )
        # S01: 401 or the sign-in page, for every method; never a CSRF refusal (that is S05).
        where = f"{method} {path}: {response.status_code}"
        assert response.status_code in {303, 401}, where
        if response.status_code == 303:
            assert response.headers["location"] == "/login", where
        else:
            assert "E1006" in response.text, where


# --- S06 RBAC matrix


ADMIN_PAGES = {
    "/admin/users": "core.users",
    "/admin/users/new": "core.users",
    "/admin/audit": "core.audit_log",
    # Open with the permission of any section; the auditor finds the journal link there (D-63).
    "/admin/settings": "settings",
    "/admin/errors": "core.integrations",
}


def test_permission_matrix_for_admin_pages(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    auditor = make_person(engine, app, "auditor", ("core.auditor",))
    planner = make_person(engine, app, "planner", ("supply_planner.approver",))
    admin = make_person(engine, app, "admin", ("core.admin",))
    clients = {}
    for person in (auditor, planner, admin):
        clients[person.login] = other_client(app)
        sign_in(clients[person.login], person)
    for path, permission in ADMIN_PAGES.items():
        assert clients["admin"].get(path).status_code == 200, path
        assert clients["planner"].get(path).status_code == 403, path
        expected = 200 if permission in {"core.audit_log", "settings"} else 403
        assert clients["auditor"].get(path).status_code == expected, path


def test_denial_is_journalled(engine: Engine, app: FastAPI, client: TestClient) -> None:
    person = make_person(engine, app, "planner", ("supply_planner.viewer",))
    sign_in(client, person)
    assert client.get("/admin/users").status_code == 403
    with Session(engine) as db:
        denied = db.scalars(select(AuditLog).where(AuditLog.action == "auth.access_denied")).one()
    assert denied.outcome == "denied" and denied.actor_login == "planner"
    assert denied.details["permission"] == "core.users"


def test_core_admin_gets_no_business_permissions(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    from app.core.auth import service

    admin = make_person(engine, app, "admin", ("core.admin",))
    with Session(engine) as db:
        granted = service.permissions_for(db, admin.id)
    assert granted == {"core.users", "core.audit_log", "core.integrations", "core.settings"}


# --- S05 CSRF


def test_post_without_token_or_from_another_origin_is_refused(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    no_token = client.post("/account/sessions/end", data={"session_id": "others"})
    assert no_token.status_code == 403 and no_token.json()["error"]["code"] == "E1004"
    token = csrf_from(client.get("/account").text)
    foreign = client.post(
        "/account/sessions/end",
        data={"session_id": "others", "csrf_token": token},
        headers={"Origin": "https://evil.example"},
    )
    assert foreign.status_code == 403
    no_origin = TestClient(app, base_url=TEST_ORIGIN)
    no_origin.cookies = client.cookies
    refused = no_origin.post(
        "/account/sessions/end", data={"session_id": "others", "csrf_token": token}
    )
    assert refused.status_code == 403
    ok = client.post("/account/sessions/end", data={"session_id": "others", "csrf_token": token})
    assert ok.status_code == 200
    with Session(engine) as db:
        failures = db.scalars(select(AuditLog).where(AuditLog.action == "auth.csrf_failed")).all()
    assert len(failures) == 3


def test_login_form_needs_its_double_submit_token(app: FastAPI, client: TestClient) -> None:
    client.get("/login")
    response = client.post("/login", data={"login": "x1", "password": "y", "csrf_token": "forged"})
    assert response.status_code == 403


# --- headers, limits


def test_security_headers_on_pages_errors_and_static(client: TestClient) -> None:
    for path in ("/login", "/no-such-page", "/static/css/app.css"):
        headers = client.get(path).headers
        assert "script-src 'self'" in headers["content-security-policy"]
        assert "unsafe-inline" not in headers["content-security-policy"]
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["referrer-policy"] == "same-origin"
        assert headers["strict-transport-security"].startswith("max-age=31536000")
        assert headers["cross-origin-opener-policy"] == "same-origin"
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert client.get("/static/css/app.css").headers["cache-control"] == "no-cache"
    assert client.get("/login").headers["cache-control"] == "no-store"


def test_cookies_are_host_prefixed_secure_and_http_only(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    page = client.get("/login")
    response = client.post(
        "/login",
        data={
            "login": person.login,
            "password": person.password,
            "csrf_token": csrf_from(page.text),
        },
        follow_redirects=False,
    )
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("__Host-kts_session=")
    for flag in ("Secure", "HttpOnly", "Path=/", "SameSite=lax"):
        assert flag.lower() in cookie.lower()
    assert "domain=" not in cookie.lower()


def test_body_over_one_megabyte_is_refused(client: TestClient) -> None:
    response = client.post(
        "/login",
        content=b"x" * (1024 * 1024 + 1),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert response.status_code == 413


# --- S10 XSS and SQLi


def test_script_in_a_name_is_shown_as_text(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    post_form(
        client,
        "/admin/users/new",
        "/admin/users",
        {"login": "mallory", "display_name": "<script>alert(1)</script>"},
    )
    html = client.get("/admin/users").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_sql_injection_in_a_filter_changes_nothing(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    auditor = make_person(engine, app, "auditor", ("core.auditor",))
    sign_in(client, auditor)
    normal = client.get("/admin/audit", params={"login": "nobody"})
    injected = client.get("/admin/audit", params={"login": "' OR 1=1--"})
    assert normal.status_code == injected.status_code == 200
    assert "auth.login" not in injected.text  # no rows leak through the injected filter
    assert client.get("/admin/audit", params={"module": "core; DROP TABLE x"}).status_code == 422
