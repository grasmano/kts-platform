"""Fixes from the WP2 security review (docs/reviews/2026-11-25-wp2-security.md).

Concurrency is tested with independent transactions in threads: the second must wait for the
first one's lock and then see the factor or link already spent.
"""

import threading
import time
from datetime import UTC, datetime, timedelta

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, update
from sqlalchemy.orm import Session

from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog, SettingVersion
from app.core.auth import service
from app.core.auth.deps import DB, SESSION_COOKIE
from app.core.auth.models import AuthToken, LoginAttempt, TokenKind, User, UserRole
from app.core.db import create_session_factory
from app.core.security import totp
from app.core.types import utc_now
from tests.integration.conftest import (
    Person,
    csrf_from,
    make_person,
    other_client,
    post_form,
    sign_in,
)

pytestmark = pytest.mark.db

SYSTEM = Actor(user_id=None, login="test")


def run_blocked(work, started: threading.Event | None = None) -> tuple[threading.Thread, list]:  # type: ignore[no-untyped-def,type-arg]
    result: list = []  # type: ignore[type-arg]

    def target() -> None:
        result.append(work())

    thread = threading.Thread(target=target)
    thread.start()
    time.sleep(0.4)
    return thread, result


def journal(engine: Engine, action: str) -> list[AuditLog]:
    with Session(engine) as db:
        return list(
            db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        )


# --- one-time use under concurrency


def test_a_link_has_exactly_one_winner(engine: Engine, app: FastAPI) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.PASSWORD_RESET, "test")
        db.commit()
    first = Session(engine)
    token, state = service.inspect_token(first, raw, lock=True)
    assert state is service.TokenState.VALID and token is not None

    def second() -> service.TokenState:
        with Session(engine) as db:
            return service.inspect_token(db, raw, lock=True)[1]

    thread, result = run_blocked(second)
    assert result == []  # waits for the first transaction
    service.consume_token(token)
    first.commit()
    first.close()
    thread.join(10)
    assert result == [service.TokenState.USED]


def test_one_totp_code_is_accepted_once_across_parallel_checks(
    engine: Engine, app: FastAPI
) -> None:
    person = make_person(engine, app, "anna")
    ring: totp.KeyRing = app.state.keyring
    assert person.secret
    code = pyotp.TOTP(person.secret).now()
    first = Session(engine)
    user = service.lock_user(first, person.id)
    assert user is not None and service.verify_totp(user, code, ring)

    def second() -> bool:
        with Session(engine) as db:
            other = service.lock_user(db, person.id)
            assert other is not None
            accepted = service.verify_totp(other, code, ring)
            db.commit()
            return accepted

    thread, result = run_blocked(second)
    assert result == []
    first.commit()
    first.close()
    thread.join(10)
    assert result == [False]


def test_a_recovery_code_is_spent_once_across_parallel_uses(engine: Engine, app: FastAPI) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        codes = service.issue_recovery_codes(db, user)
        db.commit()
    first = Session(engine)
    first_user = first.get(User, person.id)
    assert first_user is not None and service.use_recovery_code(first, first_user, codes[0])

    def second() -> bool:
        with Session(engine) as db:
            other = db.get(User, person.id)
            assert other is not None
            used = service.use_recovery_code(db, other, codes[0])
            db.commit()
            return used

    thread, result = run_blocked(second)
    first.commit()
    first.close()
    thread.join(10)
    assert result == [False]


def test_parallel_failures_are_all_counted(engine: Engine, app: FastAPI) -> None:
    person = make_person(engine, app, "anna")
    first = Session(engine)
    user = service.lock_user(first, person.id)
    assert user is not None
    service.register_failure(first, SYSTEM, user)

    def second() -> int:
        with Session(engine) as db:
            other = service.lock_user(db, person.id)
            assert other is not None
            service.register_failure(db, SYSTEM, other)
            db.commit()
            return other.failed_attempts

    thread, result = run_blocked(second)
    first.commit()
    first.close()
    thread.join(10)
    assert result == [2]


def test_ip_quota_has_no_overshoot_under_parallel_requests(engine: Engine) -> None:
    factory = create_session_factory(engine)
    granted: list[bool] = []
    lock = threading.Lock()

    def attempt() -> None:
        ok = service.reserve_ip_attempt(factory, "203.0.113.7")
        with lock:
            granted.append(ok)

    threads = [threading.Thread(target=attempt) for _ in range(30)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert granted.count(True) == service.IP_ATTEMPTS_PER_MINUTE


def test_second_factor_checks_count_towards_the_ip_quota(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    post_form(client, "/login", "/login", {"login": person.login, "password": person.password})
    for _ in range(19):
        post_form(client, "/login/mfa", "/login/mfa", {"code": "abcdef"})
    # The first wrong codes locked the account and ended the session; the quota is shared anyway.
    with Session(engine) as db:
        attempts = db.scalar(select(func.count()).select_from(LoginAttempt))
    assert attempts is not None and attempts >= 6


# --- lock respected everywhere


def lock(engine: Engine, person: Person) -> None:
    with Session(engine) as db:
        db.execute(
            update(User)
            .where(User.id == person.id)
            .values(locked_until=utc_now() + timedelta(minutes=15))
        )
        db.commit()


def test_locked_account_cannot_use_an_mfa_link(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.MFA_ENROLLMENT, "test")
        db.commit()
    lock(engine, person)
    response = post_form(client, f"/access/{raw}", f"/access/{raw}", {"password": person.password})
    assert response.status_code == 401
    with Session(engine) as db:
        assert db.scalars(select(AuthToken.used_at)).one() is None  # not spent


def test_locked_account_cannot_change_password_or_reconfirm(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    lock(engine, person)
    new = "another quite long passphrase"
    refused = post_form(
        client,
        "/account",
        "/account/password",
        {"current": person.password, "password": new, "confirm": new},
    )
    assert refused.status_code == 401
    reconfirm = post_form(
        client,
        "/account",
        "/account/mfa/codes",
        {"password": person.password, "code": person.code()},
    )
    assert reconfirm.status_code == 401


# --- session token rotation


def test_password_change_invalidates_a_copy_of_the_cookie(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    old = client.cookies.get(SESSION_COOKIE)
    copy = other_client(app)
    copy.cookies.set(SESSION_COOKIE, old or "", domain="testserver.local")
    assert copy.get("/").status_code == 200  # the copy works before
    new = "another quite long passphrase"
    post_form(
        client,
        "/account",
        "/account/password",
        {"current": person.password, "password": new, "confirm": new},
    )
    assert client.cookies.get(SESSION_COOKIE) != old
    assert client.get("/").status_code == 200
    assert copy.get("/", follow_redirects=False).status_code == 303


def test_logout_really_ends_the_server_session(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    copy = other_client(app)
    copy.cookies.set(
        SESSION_COOKIE, client.cookies.get(SESSION_COOKIE) or "", domain="testserver.local"
    )
    assert copy.get("/").status_code == 200
    post_form(client, "/", "/logout", {})
    assert copy.get("/", follow_redirects=False).status_code == 303


# --- journal contents


def test_expired_link_is_journalled_for_its_user_and_counted(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.PASSWORD_RESET, "test")
        db.execute(update(AuthToken).values(expires_at=utc_now() - timedelta(seconds=1)))
        db.commit()
    client.get("/login")  # the pre-login CSRF cookie
    token = csrf_from(client.get("/login").text)
    response = client.post(
        f"/access/{raw}", data={"password": "x" * 12, "confirm": "x" * 12, "csrf_token": token}
    )
    assert response.status_code == 404
    entry = journal(engine, "auth.token_used")[-1]
    assert (entry.object_id, entry.details["reason"]) == (str(person.id), "expired")
    assert raw not in str(entry.details)
    with Session(engine) as db:
        stored = db.get(User, person.id)
        assert stored is not None and stored.failed_attempts == 1


def test_enrolment_failure_is_journalled(engine: Engine, app: FastAPI, client: TestClient) -> None:
    person = make_person(engine, app, "anna", with_totp=False)
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.MFA_ENROLLMENT, "test")
        db.commit()
    post_form(client, f"/access/{raw}", f"/access/{raw}", {"password": person.password})
    post_form(client, "/account/mfa/enroll", "/account/mfa/enroll", {"code": "abcdef"})
    failures = [e for e in journal(engine, "auth.mfa") if e.outcome == "failure"]
    assert failures and failures[-1].details["reason"] == "enrolment_code_mismatch"


def test_own_mfa_reset_refusal_is_journalled(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    refused = post_form(
        client,
        f"/admin/users/{admin.id}",
        f"/admin/users/{admin.id}/mfa-reset",
        {"reason": "my own"},
    )
    assert refused.status_code == 403
    denied = journal(engine, "auth.access_denied")
    assert denied and denied[-1].details["reason"] == "own_mfa_reset"


def test_display_name_is_not_copied_into_the_journal(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    person = make_person(engine, app, "anna")
    sign_in(client, admin)
    post_form(
        client,
        f"/admin/users/{person.id}",
        f"/admin/users/{person.id}",
        {"login": "anna", "display_name": "Anna Secretname", "is_active": "on"},
    )
    entry = journal(engine, "users.updated")[-1]
    assert entry.details["changed"] == ["display_name"]
    assert "Secretname" not in str(entry.details) and "Anna" not in str(entry.details)


# --- validation


def test_unknown_form_field_is_refused_and_changes_nothing(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    response = post_form(
        client,
        "/admin/users/new",
        "/admin/users",
        {"login": "boris", "display_name": "Boris", "is_superuser": "1"},
    )
    assert response.status_code == 422
    with Session(engine) as db:
        assert db.scalars(select(User).where(User.login == "boris")).first() is None


def test_unknown_role_creates_no_user(engine: Engine, app: FastAPI, client: TestClient) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    response = post_form(
        client,
        "/admin/users/new",
        "/admin/users",
        {"login": "boris", "display_name": "Boris", "roles": "no.such.role"},
    )
    assert response.status_code == 422
    with Session(engine) as db:
        assert db.scalars(select(User).where(User.login == "boris")).first() is None


def test_non_ascii_digits_are_just_a_wrong_code(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    post_form(client, "/login", "/login", {"login": person.login, "password": person.password})
    response = post_form(client, "/login/mfa", "/login/mfa", {"code": "١٢٣٤٥٦"})
    assert response.status_code == 401


def test_transaction_commits_before_the_response(app: FastAPI) -> None:
    from typing import get_args

    depends = get_args(DB)[1]
    assert depends.scope == "function"


# --- CSRF source and error pages


def test_public_form_works_with_a_live_session_cookie(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    response = post_form(
        client,
        "/login",
        "/login",
        {"login": person.login, "password": person.password},
        follow_redirects=False,
    )
    assert response.status_code == 303


def test_forbidden_page_renders_for_a_browser(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "planner", ("supply_planner.viewer",))
    sign_in(client, person)
    response = client.get("/admin/users", headers={"Accept": "text/html"})
    assert response.status_code == 403
    assert "E1007" in response.text and "<html" in response.text


# --- S06: write routes checked by permission, not by declaration


WRITE_ACTIONS = [
    ("/admin/users", {"login": "boris", "display_name": "Boris"}),
    ("/admin/users/{id}", {"login": "anna", "display_name": "X", "is_active": "on"}),
    ("/admin/users/{id}/roles", {"roles": "core.admin"}),
    ("/admin/users/{id}/password-reset", {"reason": "attempt"}),
    ("/admin/users/{id}/mfa-reset", {"reason": "attempt"}),
    ("/admin/users/{id}/unlock", {}),
    ("/admin/users/{id}/sessions/end", {}),
    ("/admin/settings/core.default_language", {"value": "en"}),
    ("/admin/audit/export", {}),
]


@pytest.mark.parametrize(
    ("role", "allowed"),
    [
        # A business role has no core.* right at all.
        ("supply_planner.approver", set()),
        # The auditor reads and exports the journal, and changes nothing else: a route that asked
        # for core.audit_log instead of core.users would let the auditor in and fail here.
        ("core.auditor", {"/admin/audit/export"}),
    ],
)
def test_write_actions_need_their_permission(
    engine: Engine, app: FastAPI, client: TestClient, role: str, allowed: set[str]
) -> None:
    target = make_person(engine, app, "anna")
    other = other_client(app)
    sign_in(other, target)  # a session of the target that a refused action must not end
    with Session(engine) as db:  # a lock that a refused unlock must keep
        db.execute(
            update(User)
            .where(User.id == target.id)
            .values(locked_until=utc_now() + timedelta(hours=1))
        )
        db.commit()
    actor = make_person(engine, app, "actor", (role,))
    sign_in(client, actor)
    with Session(engine) as db:
        settings_before = db.scalar(select(func.count()).select_from(SettingVersion))
    for path, data in WRITE_ACTIONS:
        response = post_form(client, "/account", path.replace("{id}", str(target.id)), data)
        if path in allowed:
            assert response.status_code == 200, path
        else:
            assert response.status_code == 403, path
            assert "E1007" in response.text, path
    with Session(engine) as db:
        assert (
            db.scalar(
                select(func.count()).select_from(UserRole).where(UserRole.user_id == target.id)
            )
            == 0
        )
        assert db.scalar(select(func.count()).select_from(AuthToken)) == 0
        assert db.scalars(select(User).where(User.login == "boris")).first() is None
        person = db.get(User, target.id)
        assert person is not None
        assert person.display_name != "X" and person.is_active
        assert person.locked_until is not None
        assert db.scalar(select(func.count()).select_from(SettingVersion)) == settings_before
    assert other.get("/account", follow_redirects=False).status_code == 200


# --- journal screen


def add(engine: Engine, action: str, at: datetime) -> None:
    with Session(engine) as db:
        db.add(
            AuditLog(
                occurred_at=at,
                actor_login="seed",
                module="core",
                action=action,
                outcome="success",
                details={},
            )
        )
        db.commit()


def test_journal_filters_by_action_and_by_tallinn_day(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    auditor = make_person(engine, app, "auditor", ("core.auditor",))
    # 25.11 22:30 UTC is 26.11 00:30 in Tallinn.
    add(engine, "users.roles_changed", datetime(2026, 11, 25, 22, 30, tzinfo=UTC))
    add(engine, "users.unlocked", datetime(2026, 11, 25, 21, 30, tzinfo=UTC))
    sign_in(client, auditor)
    page = client.get(
        "/admin/audit", params={"date_from": "2026-11-26", "date_to": "2026-11-26"}
    ).text
    assert "users.roles_changed" in page and "users.unlocked" not in page
    only = client.get("/admin/audit", params={"action": "users.unlocked"}).text
    assert "users.unlocked" in only and "users.roles_changed" not in only


@pytest.mark.parametrize("bad", ["2026-02-30", "9999-12-31"])
def test_impossible_dates_are_an_error(
    engine: Engine, app: FastAPI, client: TestClient, bad: str
) -> None:
    auditor = make_person(engine, app, "auditor", ("core.auditor",))
    sign_in(client, auditor)
    assert client.get("/admin/audit", params={"date_to": bad}).status_code == 422


def test_export_over_the_limit_is_refused_not_truncated(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    with Session(engine) as db:
        db.add_all(
            [
                AuditLog(
                    occurred_at=utc_now(),
                    actor_login="seed",
                    module="core",
                    action="seed",
                    outcome="success",
                    details={},
                )
                for _ in range(5001)
            ]
        )
        db.commit()
    auditor = make_person(engine, app, "auditor", ("core.auditor",))
    sign_in(client, auditor)
    response = post_form(client, "/admin/audit", "/admin/audit/export", {})
    assert response.status_code == 422
    assert not journal(engine, "audit.exported")


# --- settings take effect


def test_default_language_setting_takes_effect(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, admin)
    post_form(client, "/admin/settings", "/admin/settings/core.default_language", {"value": "en"})
    fresh = TestClient(app, base_url="https://testserver")
    assert '<html lang="en"' in fresh.get("/login", headers={"Accept-Language": ""}).text
