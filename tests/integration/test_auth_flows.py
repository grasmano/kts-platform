"""Sign-in, second factor, lockout, sessions, one-time links (S02-S04, S17; SECURITY §3-§4)."""

from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from app.core.audit.models import AuditLog
from app.core.auth import service
from app.core.auth.deps import SESSION_COOKIE
from app.core.auth.models import AuthToken, TokenKind, User, UserSession
from app.core.security import passwords
from app.core.types import utc_now
from tests.integration.conftest import (
    PASSWORD,
    Person,
    make_person,
    other_client,
    post_form,
    sign_in,
)

pytestmark = pytest.mark.db


def actions(engine: Engine, action: str) -> list[AuditLog]:
    with Session(engine) as db:
        return list(
            db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        )


def password_step(client: TestClient, login: str, password: str):  # type: ignore[no-untyped-def]
    return post_form(
        client, "/login", "/login", {"login": login, "password": password}, follow_redirects=False
    )


# --- S02 second factor


def test_full_sign_in_reaches_home(engine: Engine, app: FastAPI, client: TestClient) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    response = client.get("/")
    assert response.status_code == 200
    assert "Anna" in response.text
    assert [r.outcome for r in actions(engine, "auth.login")] == ["success"]


def test_password_alone_does_not_open_the_platform(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    response = password_step(client, person.login, person.password)
    assert response.headers["location"] == "/login/mfa"
    # The pending session opens nothing but the second-factor page.
    assert client.get("/", follow_redirects=False).headers["location"] == "/login/mfa"
    assert client.get("/account", follow_redirects=False).status_code == 303


def test_wrong_code_and_replayed_code_are_refused(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    password_step(client, person.login, person.password)
    bad = post_form(client, "/login/mfa", "/login/mfa", {"code": "abcdef"})
    assert bad.status_code == 401
    code = person.code()
    ok = post_form(client, "/login/mfa", "/login/mfa", {"code": code}, follow_redirects=False)
    assert ok.status_code == 303
    # The same code a second time, in a fresh sign-in, is refused (replay).
    second = other_client(app)
    password_step(second, person.login, person.password)
    replay = post_form(second, "/login/mfa", "/login/mfa", {"code": code})
    assert replay.status_code == 401


def test_user_without_second_factor_cannot_sign_in_by_password(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "nofactor", with_totp=False)
    response = password_step(client, person.login, person.password)
    assert response.status_code == 401
    assert SESSION_COOKIE not in client.cookies


def test_recovery_code_is_single_use_and_forces_new_enrolment(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        codes = service.issue_recovery_codes(db, user)
        db.commit()
    password_step(client, person.login, person.password)
    used = post_form(client, "/login/mfa", "/login/mfa", {"code": codes[0]}, follow_redirects=False)
    assert used.headers["location"] == "/account/mfa/enroll"
    # Nothing else is reachable until a new TOTP is confirmed.
    assert client.get("/", follow_redirects=False).headers["location"] == "/account/mfa/enroll"
    assert client.get("/account/mfa/enroll").status_code == 200

    second = other_client(app)
    password_step(second, person.login, person.password)
    again = post_form(second, "/login/mfa", "/login/mfa", {"code": codes[0]})
    assert again.status_code == 401


# --- S03 brute force


def test_five_failures_lock_the_account(engine: Engine, app: FastAPI, client: TestClient) -> None:
    person = make_person(engine, app, "anna")
    for _ in range(5):
        assert password_step(client, person.login, "wrong password here").status_code == 401
    # Even the right password is refused while locked, with the same message.
    locked = password_step(client, person.login, person.password)
    assert locked.status_code == 401
    assert "Не удалось войти" in locked.text
    assert len(actions(engine, "auth.locked")) == 1
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None and user.locked_until is not None


def test_unknown_login_gets_the_same_answer(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    make_person(engine, app, "anna")
    unknown = password_step(client, "nobody", "whatever password")
    wrong = password_step(client, "anna", "whatever password")
    assert unknown.status_code == wrong.status_code == 401
    assert "Не удалось войти" in unknown.text and "Не удалось войти" in wrong.text


def test_ip_rate_limit_after_twenty_attempts(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    for _ in range(20):
        password_step(client, "nobody", "whatever password")
    limited = password_step(client, "nobody", "whatever password")
    assert limited.status_code == 429
    assert actions(engine, "auth.rate_limited")


# --- S04 sessions


def test_idle_session_expires(engine: Engine, app: FastAPI, client: TestClient) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    with Session(engine) as db:
        db.execute(update(UserSession).values(last_seen_at=utc_now() - timedelta(minutes=31)))
        db.commit()
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"


def test_absolute_lifetime_ends_the_session(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    with Session(engine) as db:
        db.execute(update(UserSession).values(expires_at=utc_now() - timedelta(seconds=1)))
        db.commit()
    assert client.get("/", follow_redirects=False).status_code == 303


def test_logout_ends_the_session_on_the_server(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    stolen = client.cookies.get(SESSION_COOKIE)
    post_form(client, "/", "/logout", {}, follow_redirects=False)
    replay = other_client(app)
    replay.cookies.set(SESSION_COOKIE, stolen or "", domain="testserver")
    assert replay.get("/", follow_redirects=False).status_code == 303


def test_role_change_ends_the_users_sessions(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    admin_client = other_client(app)
    sign_in(admin_client, admin)
    post_form(
        admin_client,
        f"/admin/users/{person.id}",
        f"/admin/users/{person.id}/roles",
        {"roles": "core.auditor"},
    )
    assert client.get("/", follow_redirects=False).status_code == 303


def test_session_token_is_stored_only_as_a_hash(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    raw = client.cookies.get(SESSION_COOKIE)
    with Session(engine) as db:
        hashes = db.scalars(select(UserSession.token_hash)).all()
    assert raw and raw not in hashes


# --- S17 last login


def test_last_login_and_failures_are_shown_after_sign_in(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    first = client.get("/?welcome=1").text
    assert "первый вход" in first
    post_form(client, "/", "/logout", {})
    password_step(client, person.login, "a wrong password!")
    sign_in(client, person)
    second = client.get("/?welcome=1").text
    assert "Предыдущий вход" in second
    assert "Неудачных попыток входа с тех пор: 1" in second


# --- links


def admin_and_target(engine: Engine, app: FastAPI) -> tuple[Person, TestClient]:
    admin = make_person(engine, app, "admin", ("core.admin",))
    admin_client = other_client(app)
    sign_in(admin_client, admin)
    return admin, admin_client


def link_from(html: str) -> str:
    start = html.index("/access/")
    return html[start : html.index("<", start)]


def test_new_user_sets_password_and_enrols_by_link(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    _, admin_client = admin_and_target(engine, app)
    page = post_form(
        admin_client,
        "/admin/users/new",
        "/admin/users",
        {"login": "boris", "display_name": "Boris"},
    )
    path = link_from(page.text)
    response = post_form(
        client, path, path, {"password": PASSWORD, "confirm": PASSWORD}, follow_redirects=False
    )
    assert response.headers["location"] == "/account/mfa/enroll"
    assert client.get("/", follow_redirects=False).status_code == 303  # not before enrolment
    enroll = client.get("/account/mfa/enroll").text
    secret = enroll.split('class="enroll-secret">')[1].split("<")[0].replace(" ", "")
    person = Person(id=0, login="boris", password=PASSWORD, secret=secret)
    done = post_form(client, "/account/mfa/enroll", "/account/mfa/enroll", {"code": person.code()})
    assert done.status_code == 200 and "Резервные коды" in done.text
    assert client.get("/").status_code == 200
    # The link worked once.
    assert client.get(path).status_code == 404


def test_weak_password_is_refused_on_the_link(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    _, admin_client = admin_and_target(engine, app)
    page = post_form(
        admin_client,
        "/admin/users/new",
        "/admin/users",
        {"login": "boris", "display_name": "Boris"},
    )
    path = link_from(page.text)
    common = next(
        line for line in passwords.common_passwords() if len(line) >= passwords.MIN_LENGTH
    )
    for weak in ("short", common, "boris"):
        refused = post_form(
            client, path, path, {"password": weak, "confirm": weak}, follow_redirects=False
        )
        assert refused.status_code == 422, (
            weak,
            refused.status_code,
            refused.headers.get("location"),
        )


def test_password_reset_link_needs_totp_afterwards(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    _, admin_client = admin_and_target(engine, app)
    person = make_person(engine, app, "anna")
    page = post_form(
        admin_client,
        f"/admin/users/{person.id}",
        f"/admin/users/{person.id}/password-reset",
        {"reason": "phone call, known number"},
    )
    assert "/access/" in page.text and "correct horse" not in page.text
    path = link_from(page.text)
    new_password = "a brand new long passphrase"
    done = post_form(
        client,
        path,
        path,
        {"password": new_password, "confirm": new_password},
        follow_redirects=False,
    )
    assert done.headers["location"].startswith("/login")
    person.password = new_password
    assert password_step(client, person.login, new_password).headers["location"] == "/login/mfa"
    assert client.get("/", follow_redirects=False).status_code == 303  # TOTP still due
    sign_in(other_client(app), person)


def test_expired_link_is_refused(engine: Engine, app: FastAPI, client: TestClient) -> None:
    _, admin_client = admin_and_target(engine, app)
    person = make_person(engine, app, "anna")
    page = post_form(
        admin_client,
        f"/admin/users/{person.id}",
        f"/admin/users/{person.id}/password-reset",
        {"reason": "in person"},
    )
    path = link_from(page.text)
    with Session(engine) as db:
        db.execute(update(AuthToken).values(expires_at=utc_now() - timedelta(seconds=1)))
        db.commit()
    assert client.get(path).status_code == 404


def test_mfa_reset_by_admin_and_not_of_oneself(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin, admin_client = admin_and_target(engine, app)
    own = post_form(
        admin_client,
        f"/admin/users/{admin.id}",
        f"/admin/users/{admin.id}/mfa-reset",
        {"reason": "trying my own"},
    )
    assert own.status_code == 403
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    page = post_form(
        admin_client,
        f"/admin/users/{person.id}",
        f"/admin/users/{person.id}/mfa-reset",
        {"reason": "lost phone, verified in person"},
    )
    # Old sessions and the old secret are gone.
    assert client.get("/", follow_redirects=False).status_code == 303
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None and user.totp_secret_enc is None
        assert (
            db.scalar(
                select(func.count())
                .select_from(AuthToken)
                .where(AuthToken.kind == TokenKind.MFA_ENROLLMENT.value)
            )
            == 1
        )
    path = link_from(page.text)
    wrong = post_form(client, path, path, {"password": "not the password"})
    assert wrong.status_code == 401
    ok = post_form(client, path, path, {"password": person.password}, follow_redirects=False)
    assert ok.headers["location"] == "/account/mfa/enroll"
