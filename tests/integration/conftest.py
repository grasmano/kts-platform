"""Fixtures for the web security tests: the app runs as the restricted role kts_app."""

import re
from collections.abc import Iterator
from dataclasses import dataclass

import pyotp
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import Engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.core.auth import service
from app.core.auth.models import Role, User, UserRole
from app.core.config import Settings
from app.core.db import create_db_engine
from app.core.security import totp
from app.main import create_app
from tests.conftest import APP_LOGIN, APP_LOGIN_PASSWORD, TEST_ORIGIN

PASSWORD = "correct horse battery staple 42"
CSRF_INPUT = re.compile(r'name="csrf_token" value="([^"]+)"')


@dataclass
class Person:
    id: int
    login: str
    password: str
    secret: str | None
    last_step: int | None = None

    def code(self) -> str:
        """A fresh TOTP code for the next time step of the test clock (see ``totp_clock``).

        Replay protection refuses a step already used, so each code moves the clock on by one
        step, as 30 real seconds would.
        """
        assert self.secret is not None
        CLOCK["step"] += 1
        step = CLOCK["step"]
        self.last_step = step
        return pyotp.TOTP(self.secret, interval=totp.STEP_SECONDS).at(step * totp.STEP_SECONDS)


CLOCK: dict[str, int] = {"step": 0}


@pytest.fixture(autouse=True)
def totp_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """The server's notion of the current TOTP step follows the test clock."""
    CLOCK["step"] = totp.current_step()
    monkeypatch.setattr(totp, "current_step", lambda now=None: CLOCK["step"])


@pytest.fixture(scope="session")
def app_engine(settings: Settings, migrated_engine: Engine) -> Iterator[Engine]:
    """The application's connection as on the server: the unprivileged login kts_web."""
    url = make_url(settings.database_url.get_secret_value()).set(
        username=APP_LOGIN, password=APP_LOGIN_PASSWORD
    )
    app_settings = settings.model_copy(
        update={"database_url": SecretStr(url.render_as_string(hide_password=False))}
    )
    engine = create_db_engine(app_settings, "web")
    yield engine
    engine.dispose()


@pytest.fixture
def app(settings: Settings, engine: Engine, app_engine: Engine) -> FastAPI:
    return create_app(settings, app_engine)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(
        app, base_url=TEST_ORIGIN, headers={"Origin": TEST_ORIGIN}, raise_server_exceptions=True
    ) as test_client:
        yield test_client


def other_client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url=TEST_ORIGIN, headers={"Origin": TEST_ORIGIN})


def make_person(
    engine: Engine,
    app: FastAPI,
    login: str,
    roles: tuple[str, ...] = (),
    *,
    with_totp: bool = True,
    password: str = PASSWORD,
) -> Person:
    ring: totp.KeyRing = app.state.keyring
    secret = totp.new_secret() if with_totp else None
    with Session(engine) as db:
        user = User(
            login=login,
            display_name=login.title(),
            is_active=True,
            failed_attempts=0,
            failures_since_login=0,
        )
        service.set_password(db, user, password)
        if secret:
            user.totp_secret_enc, user.totp_key_id = ring.encrypt(secret)
        db.add(user)
        db.flush()
        for key in roles:
            role = db.scalars(select(Role).where(Role.key == key)).one()
            db.add(UserRole(user_id=user.id, role_id=role.id))
        db.commit()
        return Person(id=user.id, login=login, password=password, secret=secret)


def csrf_from(html: str) -> str:
    found = CSRF_INPUT.search(html)
    assert found, "no CSRF field on the page"
    return found.group(1)


def sign_in(client: TestClient, person: Person) -> None:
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
    assert response.status_code == 303, response.text
    assert response.headers["location"] == "/login/mfa"
    page = client.get("/login/mfa")
    response = client.post(
        "/login/mfa",
        data={"code": person.code(), "csrf_token": csrf_from(page.text)},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert response.headers["location"].startswith("/")


def post_form(client: TestClient, page_path: str, action: str, data: dict[str, str], **kw: object):  # type: ignore[no-untyped-def]
    """Open a page, take its CSRF token, submit a form."""
    page = client.get(page_path)
    return client.post(action, data={**data, "csrf_token": csrf_from(page.text)}, **kw)  # type: ignore[arg-type]
