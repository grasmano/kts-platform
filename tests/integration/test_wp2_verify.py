"""Fixes after the WP2 verification reviews (docs/reviews/2026-11-25-wp2-security-verify.md,
2026-11-28-wp2-security-verify-2.md).

Expected values come from SECURITY_BASELINE (§3, §3.1, §4, §7) and from the review scenarios,
not from the code under test.
"""

import functools
import threading
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.orm import Session

from app.cli import reset_mfa_all, rotate_totp_key
from app.core.audit import journal as journal_module
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.auth import service
from app.core.auth.deps import SESSION_COOKIE
from app.core.auth.models import (
    AuthToken,
    LoginAttempt,
    RecoveryCode,
    SessionState,
    TokenKind,
    User,
    UserSession,
)
from app.core.config import Settings
from app.core.security.totp import KeyRing, new_key
from app.core.types import utc_now
from tests.conftest import TEST_TOTP_KEYS
from tests.integration.conftest import csrf_from, make_person, other_client, post_form, sign_in

pytestmark = pytest.mark.db

SYSTEM = Actor(user_id=None, login="test")
ENROLL = "/account/mfa/enroll"
# Passes the form model, can never be a TOTP (digits only) nor a recovery code (10 characters).
NOT_A_CODE = "abcdef"


def journal(engine: Engine, action: str) -> list[AuditLog]:
    with Session(engine) as db:
        return list(
            db.scalars(select(AuditLog).where(AuditLog.action == action).order_by(AuditLog.id))
        )


def enrolment_by_link(
    engine: Engine, app: FastAPI, client: TestClient, login: str
) -> tuple[int, str]:
    """A user without TOTP opens an MFA-reset link: (user id, the secret shown for enrolment)."""
    person = make_person(engine, app, login, with_totp=False)
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.MFA_ENROLLMENT, "test")
        db.commit()
    opened = post_form(
        client,
        f"/access/{raw}",
        f"/access/{raw}",
        {"password": person.password},
        follow_redirects=False,
    )
    assert opened.headers["location"] == ENROLL
    page = client.get(ENROLL).text
    secret = page.split('class="enroll-secret">')[1].split("<")[0].replace(" ", "")
    return person.id, secret


def stored(engine: Engine, user_id: int) -> User:
    with Session(engine) as db:
        user = db.get(User, user_id)
        assert user is not None
        return user


# --- enrolment code: quota, lock, failure count (review P1 #1)


def test_wrong_enrolment_codes_are_counted_and_lock_the_account(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    user_id, _secret = enrolment_by_link(engine, app, client, "anna")
    for attempt in range(1, 6):
        response = post_form(client, ENROLL, ENROLL, {"code": NOT_A_CODE}, follow_redirects=False)
        if attempt < 5:
            assert response.status_code == 401
            assert stored(engine, user_id).failed_attempts == attempt
    # The fifth failure locks the account (§3) and ends the enrolment session.
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert service.is_locked(stored(engine, user_id))
    assert journal(engine, "auth.locked")


def test_a_locked_account_cannot_finish_enrolment(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    user_id, secret = enrolment_by_link(engine, app, client, "anna")
    with Session(engine) as db:
        db.execute(
            update(User)
            .where(User.id == user_id)
            .values(locked_until=utc_now() + timedelta(minutes=15))
        )
        db.commit()
    response = post_form(
        client, ENROLL, ENROLL, {"code": pyotp.TOTP(secret).now()}, follow_redirects=False
    )
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert stored(engine, user_id).totp_secret_enc is None
    assert client.get("/", follow_redirects=False).headers["location"] == "/login"


def test_enrolment_codes_take_the_ip_quota(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    user_id, secret = enrolment_by_link(engine, app, client, "anna")
    with Session(engine) as db:
        db.add_all([LoginAttempt(ip="testclient", at=utc_now()) for _ in range(20)])
        db.commit()
    response = post_form(client, ENROLL, ENROLL, {"code": pyotp.TOTP(secret).now()})
    assert response.status_code == 429
    assert stored(engine, user_id).totp_secret_enc is None


# --- parallel confirmations of one enrolment (review P1 #2)


def test_parallel_enrolment_confirmations_have_one_winner(
    engine: Engine, app: FastAPI, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_id, secret = enrolment_by_link(engine, app, client, "anna")
    cookie = client.cookies.get(SESSION_COOKIE)
    token = csrf_from(client.get(ENROLL).text)
    code = pyotp.TOTP(secret).now()
    # Both requests meet here: each has passed CSRF and loaded the same session, and neither
    # holds the user row yet. Then they race for it.
    meeting = threading.Barrier(2, timeout=20)
    lock_user = service.lock_user

    def lock_after_both_loaded(db: Session, uid: int) -> User | None:
        meeting.wait()
        return lock_user(db, uid)

    monkeypatch.setattr(service, "lock_user", lock_after_both_loaded)
    results: list[tuple[int, str, bool]] = []

    def confirm() -> None:
        response = other_client(app).post(
            ENROLL,
            data={"code": code, "csrf_token": token},
            headers={"Cookie": f"{SESSION_COOKIE}={cookie}"},
            follow_redirects=False,
        )
        sets_cookie = any(
            SESSION_COOKIE in header for header in response.headers.get_list("set-cookie")
        )
        results.append((response.status_code, response.headers.get("location", ""), sets_cookie))

    threads = [threading.Thread(target=confirm) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    # The winner gets the codes and a new cookie; the loser changes nothing, the cookie neither
    # (a deletion arriving after the winner's answer would sign the browser out).
    assert sorted(results) == [(200, "", True), (303, "/", False)]
    assert len(journal(engine, "auth.mfa_enrolled")) == 1
    with Session(engine) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(RecoveryCode)
                .where(RecoveryCode.user_id == user_id)
            )
            == 10
        )
        # The winner's session lives on: the loser did not end it.
        assert (
            db.scalar(
                select(func.count())
                .select_from(UserSession)
                .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            )
            == 1
        )


# --- recovery-code sign-in gets a full session (review P1 #5)


def test_after_a_recovery_code_and_a_new_totp_the_session_has_the_full_term(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        codes = service.issue_recovery_codes(db, user)
        db.commit()
    post_form(client, "/login", "/login", {"login": person.login, "password": person.password})
    used = post_form(client, "/login/mfa", "/login/mfa", {"code": codes[0]}, follow_redirects=False)
    assert used.headers["location"] == ENROLL
    page = client.get(ENROLL).text
    secret = page.split('class="enroll-secret">')[1].split("<")[0].replace(" ", "")
    done = post_form(client, ENROLL, ENROLL, {"code": pyotp.TOTP(secret).now()})
    assert done.status_code == 200
    with Session(engine) as db:
        session = db.scalars(
            select(UserSession).where(
                UserSession.user_id == person.id, UserSession.revoked_at.is_(None)
            )
        ).one()
        # 12 h absolute (§4), not the 10 minutes of the sign-in step.
        assert session.state == "active"
        assert session.expires_at > utc_now() + timedelta(hours=11)


# --- CSRF token in the header only (review P1 #4)


def test_a_session_form_with_the_csrf_token_only_in_the_header_works(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    token = csrf_from(client.get("/account").text)
    response = client.post(
        "/account/sessions/end",
        data={"session_id": "others"},
        headers={"X-CSRF-Token": token},
        follow_redirects=False,
    )
    # Done (the account page again), not 422 for a missing form field.
    assert response.status_code == 200, response.text
    missing = client.post(
        "/account/sessions/end", data={"session_id": "others"}, follow_redirects=False
    )
    assert missing.status_code == 403 and "E1004" in missing.text


# --- opening an expired link is journalled (review P1 #8)


@pytest.mark.parametrize("state", ["expired", "used"])
def test_opening_a_link_that_no_longer_works_is_journalled(
    engine: Engine, app: FastAPI, client: TestClient, state: str
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.PASSWORD_RESET, "test")
        db.flush()
        token = db.scalars(select(AuthToken).where(AuthToken.user_id == user.id)).one()
        if state == "expired":
            token.expires_at = utc_now() - timedelta(minutes=1)
        else:
            token.used_at = utc_now()
        db.commit()
    response = client.get(f"/access/{raw}")
    assert response.status_code == 404
    entry = journal(engine, "auth.token_used")[-1]
    assert entry.object_id == str(person.id) and entry.actor_login == person.login
    assert entry.details == {"reason": state, "kind": "password_reset", "step": "opened"}
    assert raw not in str(entry.details)
    # Opening is not a submitted credential: no failure is counted.
    assert stored(engine, person.id).failed_attempts == 0


# --- TOTP key commands (review P1 #6, #7)


def test_after_a_lost_key_reset_the_next_rotation_succeeds(
    settings: Settings, engine: Engine, app: FastAPI
) -> None:
    from tests.integration.test_cli import cli

    person = make_person(engine, app, "anna", with_totp=False)
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        policy = service.SessionPolicy(idle=timedelta(minutes=30), absolute=timedelta(hours=12))
        record, _ = service.start_session(db, user, SessionState.ENROLLMENT, None, None, policy)
        service.begin_enrollment(record, KeyRing.parse(TEST_TOTP_KEYS))
        db.commit()
    replacement = f"t9:{new_key()}"  # the old keys are lost
    reset = cli(settings, "reset-mfa", "--all", keys=replacement)
    assert reset.returncode == 0, reset.stdout + reset.stderr
    rotated = cli(settings, "rotate-totp-key", keys=replacement)
    assert rotated.returncode == 0, rotated.stdout + rotated.stderr
    with Session(engine) as db:
        assert (
            db.scalar(
                select(func.count())
                .select_from(UserSession)
                .where(UserSession.pending_totp_enc.is_not(None))
            )
            == 0
        )


def test_rotation_waits_for_a_parallel_change_and_keeps_it(
    settings: Settings, engine: Engine, app: FastAPI
) -> None:
    person = make_person(engine, app, "anna")
    old_ring = KeyRing.parse(TEST_TOTP_KEYS)
    new_ring_text = f"t3:{new_key()},{TEST_TOTP_KEYS}"
    new_ring = KeyRing.parse(new_ring_text)
    rotating = settings.model_copy(update={"totp_keys": SecretStr(new_ring_text)})
    blocker = Session(engine)
    user = service.lock_user(blocker, person.id)  # a re-binding in progress
    assert user is not None
    thread = threading.Thread(target=rotate_totp_key, args=(rotating,))
    thread.start()
    time.sleep(1.0)
    assert thread.is_alive()  # the rotation waits for the row instead of reading it
    changed = "JBSWY3DPEHPK3PXP"
    user.totp_secret_enc, user.totp_key_id = old_ring.encrypt(changed)
    blocker.commit()
    blocker.close()
    thread.join(30)
    after = stored(engine, person.id)
    assert after.totp_key_id == "t3" and after.totp_secret_enc is not None
    assert new_ring.decrypt(after.totp_secret_enc, "t3") == changed


# --- verification cycle 2 (docs/reviews/2026-11-28-wp2-security-verify-2.md)


def test_a_confirmed_enrolment_ends_the_run_of_failures(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        codes = service.issue_recovery_codes(db, user)
        db.commit()
    post_form(client, "/login", "/login", {"login": person.login, "password": person.password})
    post_form(client, "/login/mfa", "/login/mfa", {"code": codes[0]})
    page = client.get(ENROLL).text
    secret = page.split('class="enroll-secret">')[1].split("<")[0].replace(" ", "")
    for _ in range(4):
        assert post_form(client, ENROLL, ENROLL, {"code": NOT_A_CODE}).status_code == 401
    assert stored(engine, person.id).failed_attempts == 4
    assert post_form(client, ENROLL, ENROLL, {"code": pyotp.TOTP(secret).now()}).status_code == 200
    # Five failures in a row lock (§3): after a success the next failure is the first one.
    after = stored(engine, person.id)
    assert after.failed_attempts == 0 and not service.is_locked(after)


def test_rotation_drops_the_pending_secret_of_an_idle_session(
    settings: Settings, engine: Engine, app: FastAPI
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        policy = service.SessionPolicy(idle=timedelta(minutes=30), absolute=timedelta(hours=12))
        record, _ = service.start_session(db, user, SessionState.ACTIVE, None, None, policy)
        service.begin_enrollment(record, KeyRing.parse(TEST_TOTP_KEYS))
        # Within its 12 h term, but idle for longer than 30 min: sign-in would refuse it.
        record.last_seen_at = utc_now() - timedelta(minutes=31)
        record_id = record.id
        db.commit()
    rotating = settings.model_copy(
        update={"totp_keys": SecretStr(f"t3:{new_key()},{TEST_TOTP_KEYS}")}
    )
    rotate_totp_key(rotating)
    with Session(engine) as db:
        idle = db.get(UserSession, record_id)
        assert idle is not None and idle.pending_totp_enc is None


def lock_waits(engine: Engine) -> int:
    with Session(engine) as db:
        count = db.scalar(
            text(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE wait_event_type = 'Lock' AND datname = current_database()"
            )
        )
        return int(count or 0)


def at_least(engine: Engine, waiters: int) -> bool:
    return lock_waits(engine) >= waiters


def waiting_for_a_lock(engine: Engine) -> bool:
    return lock_waits(engine) > 0


def wait_until(condition: Callable[[], bool], seconds: float = 15) -> None:
    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, "the expected lock wait did not happen"
        time.sleep(0.05)


def test_the_mfa_reset_takes_locks_in_the_order_of_a_link_in_use(
    settings: Settings, engine: Engine, app: FastAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.PASSWORD_RESET, "test")
        db.commit()
    # A request using the link: the token first (access_submit), then the user.
    request = Session(engine)
    request.execute(text("SET LOCAL lock_timeout = '10s'"))
    assert service.inspect_token(request, raw, lock=True)[1] is service.TokenState.VALID
    thread = threading.Thread(target=reset_mfa_all, args=(settings,))
    thread.start()
    try:
        wait_until(lambda: waiting_for_a_lock(engine))  # the reset waits for the token...
        assert service.lock_user(request, person.id) is not None  # ...not holding the user
    finally:
        request.commit()  # always release, or a failure would leave the reset hanging
        request.close()
        thread.join(30)
    assert not thread.is_alive()
    assert f"{person.login}\t" in capsys.readouterr().out
    assert stored(engine, person.id).totp_secret_enc is None


def test_the_session_row_is_written_only_after_the_user_row_is_locked(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    user_id, secret = enrolment_by_link(engine, app, client, "anna")
    token = csrf_from(client.get(ENROLL).text)
    with Session(engine) as db:
        # Old enough for "last seen" to be updated by this request.
        db.execute(
            update(UserSession)
            .where(UserSession.user_id == user_id, UserSession.revoked_at.is_(None))
            .values(last_seen_at=utc_now() - timedelta(minutes=2))
        )
        db.commit()
    blocker = Session(engine)
    assert service.lock_user(blocker, user_id) is not None
    thread = threading.Thread(
        target=lambda: client.post(
            ENROLL, data={"code": pyotp.TOTP(secret).now(), "csrf_token": token}
        )
    )
    thread.start()
    probe = Session(engine)
    try:
        wait_until(lambda: waiting_for_a_lock(engine))  # the request waits for the user row
        # The request holds no lock on its session row while it waits (order user -> session).
        probe.execute(
            select(UserSession.id)
            .where(UserSession.user_id == user_id)
            .with_for_update(nowait=True)
        ).all()
    finally:
        probe.rollback()
        probe.close()
        blocker.commit()  # always release, or a failure would leave the request hanging
        blocker.close()
        thread.join(30)
    assert stored(engine, user_id).totp_secret_enc is not None


# --- verification cycle 3 (docs/reviews/2026-11-28-wp2-security-verify-3.md)


def counters(engine: Engine, user_id: int) -> tuple[int, int]:
    user = stored(engine, user_id)
    return user.failed_attempts, user.failures_since_login


@pytest.mark.parametrize("path", ["/account/mfa/codes", "/account/password"])
def test_a_successful_reconfirmation_ends_the_run_but_keeps_the_history(
    engine: Engine, app: FastAPI, client: TestClient, path: str
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    if path == "/account/password":
        wrong = {"current": "not-the-password", "password": "x", "confirm": "x"}
        right = {"current": person.password, "password": "x", "confirm": "y"}  # 422 after it
    else:
        wrong = {"password": person.password, "code": NOT_A_CODE}
        right = {"password": person.password, "code": person.code()}
    for _ in range(2):
        assert post_form(client, "/account", path, wrong).status_code == 401
    assert counters(engine, person.id) == (2, 2)
    post_form(client, "/account", path, right)
    # The lock counter starts again; the failures shown since the last login stay (D-54).
    assert counters(engine, person.id) == (0, 2)


def test_a_request_with_a_just_rotated_token_leaves_the_cookie_alone(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    old = client.cookies.get(SESSION_COOKIE)
    token = csrf_from(client.get("/account").text)
    # The first request of the browser rotates the token (a factor change)...
    post_form(
        client,
        "/account",
        "/account/mfa/codes",
        {"password": person.password, "code": person.code()},
    )
    assert client.cookies.get(SESSION_COOKIE) != old
    # ...then a second one, sent before with the old cookie, arrives late.
    late = other_client(app)
    for accept in ("text/html", "application/json"):
        response = late.post(
            "/account/sessions/end",
            data={"session_id": "others", "csrf_token": token},
            headers={"Cookie": f"{SESSION_COOKIE}={old}", "Accept": accept},
            follow_redirects=False,
        )
        assert response.status_code in {303, 401}
        assert not any(
            SESSION_COOKIE in header for header in response.headers.get_list("set-cookie")
        )


def test_the_emergency_reset_journals_each_account_with_its_reset(
    settings: Settings, engine: Engine, app: FastAPI, capsys: pytest.CaptureFixture[str]
) -> None:
    active = make_person(engine, app, "anna")
    gone = make_person(engine, app, "boris")
    with Session(engine) as db:
        db.execute(update(User).where(User.id == gone.id).values(is_active=False))
        db.commit()
    reset_mfa_all(settings)
    capsys.readouterr()
    entries = [
        e for e in journal(engine, "auth.mfa") if e.details.get("reason") == "emergency_reset"
    ]
    assert {e.object_id for e in entries} == {str(active.id), str(gone.id)}


def test_the_admin_mfa_reset_takes_locks_in_the_order_of_a_link_in_use(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    person = make_person(engine, app, "anna")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.PASSWORD_RESET, "test")
        db.commit()
    sign_in(client, admin)
    token = csrf_from(client.get(f"/admin/users/{person.id}").text)
    request = Session(engine)
    request.execute(text("SET LOCAL lock_timeout = '10s'"))
    assert service.inspect_token(request, raw, lock=True)[1] is service.TokenState.VALID
    results: list[int] = []
    thread = threading.Thread(
        target=lambda: results.append(
            client.post(
                f"/admin/users/{person.id}/mfa-reset",
                data={"reason": "lost phone", "csrf_token": token},
            ).status_code
        )
    )
    thread.start()
    try:
        wait_until(lambda: waiting_for_a_lock(engine))  # the reset waits for the token...
        assert service.lock_user(request, person.id) is not None  # ...not holding the user
    finally:
        request.commit()
        request.close()
        thread.join(30)
    assert results == [200]


# --- verification cycle 4 (docs/reviews/2026-11-28-wp2-security-verify-4.md)


def test_a_failed_journal_entry_rolls_back_that_account_reset(
    settings: Settings,
    engine: Engine,
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    first = make_person(engine, app, "anna")
    second = make_person(engine, app, "boris")
    write = journal_module.write

    def failing_for_boris(db: Session, actor: Actor, **entry: Any) -> None:
        if entry.get("action") == "auth.mfa" and entry.get("object_id") == second.id:
            raise RuntimeError("journal unavailable")
        write(db, actor, **entry)

    monkeypatch.setattr(journal_module, "write", failing_for_boris)
    with pytest.raises(RuntimeError):
        reset_mfa_all(settings)
    capsys.readouterr()
    # The account whose event failed keeps its factor: the reset and its event are one.
    assert stored(engine, second.id).totp_secret_enc is not None
    assert stored(engine, first.id).totp_secret_enc is None
    resets = [
        e for e in journal(engine, "auth.mfa") if e.details.get("reason") == "emergency_reset"
    ]
    assert [e.object_id for e in resets] == [str(first.id)]


def test_issuing_and_using_links_of_one_user_wait_for_one_lock(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin = make_person(engine, app, "admin", ("core.admin",))
    person = make_person(engine, app, "anna", with_totp=False)
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        raw = service.issue_token(db, SYSTEM, user, TokenKind.MFA_ENROLLMENT, "test")
        db.commit()
    link_user = other_client(app)
    link_page = link_user.get(f"/access/{raw}")
    sign_in(client, admin)
    admin_token = csrf_from(client.get(f"/admin/users/{person.id}").text)
    holder = Session(engine)
    service.lock_user_links(holder, person.id)  # e.g. a reset that has just issued a link

    def use_the_link() -> None:
        link_user.post(
            f"/access/{raw}",
            data={"password": person.password, "csrf_token": csrf_from(link_page.text)},
        )

    def reset_the_password() -> None:
        client.post(
            f"/admin/users/{person.id}/password-reset",
            data={"reason": "forgotten", "csrf_token": admin_token},
        )

    calls = [use_the_link, reset_the_password]
    threads = [threading.Thread(target=call) for call in calls]
    try:
        for waiting, thread in enumerate(threads, start=1):
            thread.start()
            # Each request waits for the user's link lock: one more waiter per request.
            wait_until(functools.partial(at_least, engine, waiting))
    finally:
        holder.commit()
        holder.close()
        for thread in threads:
            thread.join(30)
    assert not any(thread.is_alive() for thread in threads)


# --- verification cycle 5 (docs/reviews/2026-11-28-wp2-security-verify-5.md)


@pytest.mark.parametrize("user_id", [1, 2**31, 2**63 - 1])
def test_the_link_lock_takes_the_full_bigint_id_range(engine: Engine, user_id: int) -> None:
    # core.app_user.id is BIGINT: the advisory key must not be limited to 32 bits.
    with Session(engine) as db:
        service.lock_user_links(db, user_id)
        db.rollback()
