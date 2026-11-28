"""The user's own account: sessions, password, TOTP re-enrolment, recovery codes (S17, D-54)."""

import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.auth.models import RecoveryCode, User, UserSession
from tests.integration.conftest import Person, make_person, other_client, post_form, sign_in

pytestmark = pytest.mark.db


def two_sessions(engine: Engine, app: FastAPI, client: TestClient) -> tuple[Person, TestClient]:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    laptop = other_client(app)
    sign_in(laptop, person)
    return person, laptop


def test_my_sessions_lists_and_ends_another_session(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    _person, laptop = two_sessions(engine, app, client)
    page = client.get("/account").text
    assert page.count('name="session_id" value="') == 2  # the other session plus "others"
    other_id = re.search(r'name="session_id" value="(\d+)"', page)
    assert other_id
    post_form(client, "/account", "/account/sessions/end", {"session_id": other_id.group(1)})
    assert laptop.get("/", follow_redirects=False).status_code == 303
    assert client.get("/").status_code == 200


def test_sign_out_everywhere_else(engine: Engine, app: FastAPI, client: TestClient) -> None:
    _person, laptop = two_sessions(engine, app, client)
    post_form(client, "/account", "/account/sessions/end", {"session_id": "others"})
    assert laptop.get("/", follow_redirects=False).status_code == 303
    assert client.get("/").status_code == 200


def test_cannot_end_someone_elses_session(engine: Engine, app: FastAPI, client: TestClient) -> None:
    person = make_person(engine, app, "anna")
    other = make_person(engine, app, "boris")
    sign_in(client, person)
    boris = other_client(app)
    sign_in(boris, other)
    with Session(engine) as db:
        foreign = db.scalars(select(UserSession.id).where(UserSession.user_id == other.id)).one()
    response = post_form(client, "/account", "/account/sessions/end", {"session_id": str(foreign)})
    assert response.status_code == 404
    assert boris.get("/").status_code == 200


def test_change_password_needs_the_current_one_and_ends_other_sessions(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person, laptop = two_sessions(engine, app, client)
    new = "another quite long passphrase"
    wrong = post_form(
        client,
        "/account",
        "/account/password",
        {"current": "not it at all", "password": new, "confirm": new},
    )
    assert wrong.status_code == 401
    ok = post_form(
        client,
        "/account",
        "/account/password",
        {"current": person.password, "password": new, "confirm": new},
    )
    assert ok.status_code == 200
    assert laptop.get("/", follow_redirects=False).status_code == 303
    assert client.get("/").status_code == 200


def test_reenrol_requires_password_and_current_code(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    refused = post_form(
        client, "/account", "/account/mfa/reenroll", {"password": person.password, "code": "123456"}
    )
    assert refused.status_code == 401
    accepted = post_form(
        client,
        "/account",
        "/account/mfa/reenroll",
        {"password": person.password, "code": person.code()},
        follow_redirects=False,
    )
    assert accepted.headers["location"] == "/account/mfa/enroll"
    page = client.get("/account/mfa/enroll").text
    secret = page.split('class="enroll-secret">')[1].split("<")[0].replace(" ", "")
    new_person = Person(id=person.id, login=person.login, password=person.password, secret=secret)
    done = post_form(
        client, "/account/mfa/enroll", "/account/mfa/enroll", {"code": new_person.code()}
    )
    assert "Резервные коды" in done.text
    # The old secret no longer works for sign-in; the new one does.
    old = other_client(app)
    post_form(old, "/login", "/login", {"login": person.login, "password": person.password})
    assert post_form(old, "/login/mfa", "/login/mfa", {"code": person.code()}).status_code == 401
    sign_in(other_client(app), new_person)


def test_new_recovery_codes_replace_the_old_ones(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    person = make_person(engine, app, "anna")
    sign_in(client, person)
    first = post_form(
        client,
        "/account",
        "/account/mfa/codes",
        {"password": person.password, "code": person.code()},
    )
    second = post_form(
        client,
        "/account",
        "/account/mfa/codes",
        {"password": person.password, "code": person.code()},
    )
    first_codes = set(re.findall(r"<code>([a-z0-9]{5}-[a-z0-9]{5})</code>", first.text))
    second_codes = set(re.findall(r"<code>([a-z0-9]{5}-[a-z0-9]{5})</code>", second.text))
    assert len(first_codes) == len(second_codes) == 10 and not first_codes & second_codes
    with Session(engine) as db:
        stored = db.scalars(
            select(RecoveryCode.code_hash).where(RecoveryCode.user_id == person.id)
        ).all()
        user = db.get(User, person.id)
    assert len(stored) == 10
    assert user is not None
    assert not any(code.replace("-", "") in stored for code in second_codes)  # hashes only
