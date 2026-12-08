"""Integration credentials through the web interface (D-64, D-59, S18).

A fictional integration ``demo`` stands in for Erply: its checker accepts one password and
records every attempt, so the tests see when the server tried a connection and with what.
"""

import json
import logging
from collections.abc import Iterator
from enum import StrEnum
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core import settings_store
from app.core.audit.models import AuditLog
from app.core.credentials import service as credentials
from app.core.credentials.models import IntegrationCredential
from app.core.errors import ErrorCode
from app.core.security.secret_box import SecretBox
from tests.conftest import TEST_SECRET_KEYS
from tests.integration.conftest import Person, csrf_from, make_person, post_form, sign_in

pytestmark = pytest.mark.db

PAGE = "/admin/integrations/demo"
# A marker value: it must never appear in a page, the journal or the technical log.
FIRST = "Marker-Pass-11111"
SECOND = "Marker-Pass-22222"
WRONG = "Marker-Pass-wrong"


class DemoError(StrEnum):
    REFUSED = "E1018"


class Checker:
    def __init__(self) -> None:
        self.tried: list[credentials.Credentials] = []
        self.crash = False

    def __call__(self, candidate: credentials.Credentials) -> StrEnum | None:
        self.tried.append(candidate)
        if self.crash:
            raise RuntimeError(f"server said: bad password {candidate.password}")
        return None if candidate.password in {FIRST, SECOND} else DemoError.REFUSED


@pytest.fixture
def checker(monkeypatch: pytest.MonkeyPatch) -> Iterator[Checker]:
    monkeypatch.setattr(settings_store, "SECTIONS", dict(settings_store.SECTIONS))
    monkeypatch.setattr(credentials, "INTEGRATIONS", dict(credentials.INTEGRATIONS))
    found = Checker()
    credentials.register_integration(
        credentials.Integration(
            key="demo",
            title_key="ui.settings.section.integrations",
            account_label_key="ui.integrations.version",
            username_label_key="ui.auth.login",
            checker=found,
        )
    )
    yield found


def admin(engine: Engine, app: FastAPI, client: TestClient) -> Person:
    person = make_person(engine, app, "admin", ("core.admin",))
    sign_in(client, person)
    return person


def submit(
    client: TestClient,
    person: Person,
    new_password: str,
    *,
    code: str | None = None,
    account: str = "123456",
    username: str = "api-reader",
) -> Any:
    response: Any = post_form(
        client,
        PAGE,
        f"{PAGE}/credentials",
        {
            "account": account,
            "username": username,
            "new_password": new_password,
            "password": person.password,
            "code": code if code is not None else person.code(),
        },
    )
    return response


def rows(engine: Engine) -> list[IntegrationCredential]:
    with Session(engine) as db:
        return list(
            db.scalars(select(IntegrationCredential).order_by(IntegrationCredential.version)).all()
        )


def journal_text(engine: Engine) -> str:
    with Session(engine) as db:
        entries = db.scalars(select(AuditLog)).all()
        return json.dumps([[e.action, e.outcome, e.details] for e in entries], ensure_ascii=False)


def box() -> SecretBox:
    return SecretBox.parse(TEST_SECRET_KEYS)


def test_credentials_are_checked_saved_encrypted_and_never_shown(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    checker: Checker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    person = admin(engine, app, client)
    assert 'href="/admin/integrations/demo"' in client.get("/admin/settings/integrations").text
    saved = submit(client, person, FIRST)
    assert saved.status_code == 200, saved.text
    assert [c.password for c in checker.tried] == [FIRST]
    [row] = rows(engine)
    assert (row.version, row.status, row.account, row.username) == (
        1,
        "active",
        "123456",
        "api-reader",
    )
    assert row.secret_enc is not None and FIRST not in row.secret_enc
    assert box().decrypt(row.secret_enc, row.key_id or "") == FIRST
    page = client.get(PAGE).text
    assert "api-reader" in page and "задан (не показывается)" in page
    for text in (saved.text, page, journal_text(engine), caplog.text):
        assert FIRST not in text
    # The journal records the change without values.
    with Session(engine) as db:
        change = db.scalars(
            select(AuditLog).where(AuditLog.action == "integrations.credentials_changed")
        ).one()
    assert change.outcome == "success"
    assert change.details == {
        "integration": "demo",
        "version": 1,
        "account_changed": True,
        "username_changed": True,
        "previous_mark": None,
    }
    with Session(engine) as db:
        working = credentials.decrypt_active(db, box(), "demo")
    assert (working.account, working.password) == ("123456", FIRST)
    assert FIRST not in repr(working)


def test_a_failed_check_keeps_the_working_credentials(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    checker: Checker,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    person = admin(engine, app, client)
    submit(client, person, FIRST)
    refused = submit(client, person, WRONG, account="999")
    assert refused.status_code == 422
    assert "E1018" in refused.text and "Рабочие реквизиты не изменены" in refused.text
    [row] = rows(engine)
    assert (row.version, row.status, row.account) == (1, "active", "123456")
    assert box().decrypt(row.secret_enc or "", row.key_id or "") == FIRST
    # A crashing checker is a failed check too, and its message goes nowhere.
    checker.crash = True
    crashed = submit(client, person, SECOND)
    assert crashed.status_code == 422 and "E1018" in crashed.text
    assert len(rows(engine)) == 1
    for text in (refused.text, crashed.text, journal_text(engine), caplog.text):
        assert WRONG not in text and SECOND not in text and FIRST not in text
    with Session(engine) as db:
        failures = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "integrations.credentials_changed",
                AuditLog.outcome == "failure",
            )
        ).all()
    assert [f.details for f in failures] == [{"integration": "demo", "code": "E1018"}] * 2


def test_new_credentials_supersede_the_old_and_drop_their_password_and_mark(
    engine: Engine, app: FastAPI, client: TestClient, checker: Checker
) -> None:
    person = admin(engine, app, client)
    submit(client, person, FIRST)
    marked = post_form(
        client,
        PAGE,
        f"{PAGE}/mark",
        {"mark": "development", "version": "1", "password": person.password, "code": person.code()},
    )
    assert marked.status_code == 200
    assert rows(engine)[0].rights_mark == "development"
    submit(client, person, SECOND, username="api-reader")
    old, new = rows(engine)
    assert (old.status, old.secret_enc, old.key_id, old.ended_at is not None) == (
        "superseded",
        None,
        None,
        True,
    )
    assert (new.version, new.status, new.rights_mark) == (2, "active", "none")
    assert box().decrypt(new.secret_enc or "", new.key_id or "") == SECOND
    with Session(engine) as db:
        change = db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "integrations.credentials_changed")
            .order_by(AuditLog.id.desc())
        ).first()
    assert change is not None
    assert change.details["username_changed"] is False
    assert change.details["previous_mark"] == "development"


def test_every_change_needs_the_password_and_a_current_code(
    engine: Engine, app: FastAPI, client: TestClient, checker: Checker
) -> None:
    person = admin(engine, app, client)
    refused = submit(client, person, FIRST, code="000000")
    assert refused.status_code == 401
    assert checker.tried == [] and rows(engine) == []
    submit(client, person, FIRST)
    wrong_password = post_form(
        client,
        PAGE,
        f"{PAGE}/mark",
        {"mark": "verified", "version": "1", "password": "wrong-one", "code": person.code()},
    )
    assert wrong_password.status_code == 401
    no_code = post_form(
        client, PAGE, f"{PAGE}/remove", {"password": person.password, "code": "123"}
    )
    assert no_code.status_code == 401
    [row] = rows(engine)
    assert (row.status, row.rights_mark) == ("active", "none")
    # Failures count towards the lockout like any re-confirmation (D-54).
    with Session(engine) as db:
        failed = db.scalars(
            select(AuditLog).where(AuditLog.action == "auth.mfa", AuditLog.outcome == "failure")
        ).all()
    assert len(failed) == 3


def test_removal_ends_the_active_version(
    engine: Engine, app: FastAPI, client: TestClient, checker: Checker
) -> None:
    person = admin(engine, app, client)
    submit(client, person, FIRST)
    removed = post_form(
        client, PAGE, f"{PAGE}/remove", {"password": person.password, "code": person.code()}
    )
    assert removed.status_code == 200
    [row] = rows(engine)
    assert (row.status, row.secret_enc) == ("removed", None)
    with Session(engine) as db, pytest.raises(Exception) as missing:
        credentials.decrypt_active(db, box(), "demo")
    assert getattr(missing.value, "code", None) == ErrorCode.INTEGRATION_NOT_SET
    again = post_form(
        client, PAGE, f"{PAGE}/remove", {"password": person.password, "code": person.code()}
    )
    assert again.status_code == 409


def test_without_the_key_nothing_is_tried_or_saved(
    engine: Engine, app: FastAPI, client: TestClient, checker: Checker
) -> None:
    app.state.secret_box = None
    person = admin(engine, app, client)
    page = client.get(PAGE).text
    assert "KTS_SECRET_KEYS" in page
    token = csrf_from(page)
    refused = client.post(
        f"{PAGE}/credentials",
        data={
            "account": "1",
            "username": "u",
            "new_password": FIRST,
            "password": person.password,
            "code": person.code(),
            "csrf_token": token,
        },
    )
    assert refused.status_code == 503 and "E1017" in refused.text
    assert checker.tried == [] and rows(engine) == []


def test_the_integration_pages_need_core_integrations(
    engine: Engine, app: FastAPI, client: TestClient, checker: Checker
) -> None:
    person = make_person(engine, app, "la_admin", ("logistics_audit.admin",))
    sign_in(client, person)
    assert client.get(PAGE).status_code == 403
    token = csrf_from(client.get("/account").text)
    for action, data in (
        ("credentials", {"account": "1", "username": "u", "new_password": FIRST}),
        ("mark", {"mark": "verified", "version": "1"}),
        ("remove", {}),
    ):
        response = client.post(
            f"{PAGE}/{action}",
            data={**data, "password": person.password, "code": person.code(), "csrf_token": token},
        )
        assert response.status_code == 403, action
    assert checker.tried == [] and rows(engine) == []
    with Session(engine) as db:
        denied = db.scalars(select(AuditLog).where(AuditLog.action == "auth.access_denied")).all()
    assert {d.details["permission"] for d in denied} == {"core.integrations"}
    assert 'href="/admin/integrations/demo"' not in client.get("/admin/settings/integrations").text


def test_an_unknown_integration_is_not_found(
    engine: Engine, app: FastAPI, client: TestClient, checker: Checker
) -> None:
    admin(engine, app, client)
    assert client.get("/admin/integrations/nothing").status_code == 404


def test_erply_is_registered_with_its_page_and_labels(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    admin(engine, app, client)
    assert 'href="/admin/integrations/erply"' in client.get("/admin/settings/integrations").text
    page = client.get("/admin/integrations/erply").text
    assert "Номер аккаунта Erply (clientCode)" in page
    assert "Реквизиты не заданы" in page
    assert credentials.INTEGRATIONS["erply"].checker.__name__ == "check_connection"
