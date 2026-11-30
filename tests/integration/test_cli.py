"""Server commands (SECURITY §3, §6.1, §14; S14), run as child processes like on the server."""

import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.core.audit.models import AuditLog
from app.core.auth.models import AuthToken, User, UserSession
from app.core.config import Settings
from app.core.security.totp import KeyRing, new_key
from tests.conftest import TEST_ORIGIN, TEST_TOTP_KEYS
from tests.integration.conftest import make_person, other_client, sign_in

pytestmark = pytest.mark.db

PROJECT_ROOT = Path(__file__).resolve().parents[2]


def cli(
    settings: Settings,
    *args: str,
    keys: str = TEST_TOTP_KEYS,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "KTS_DATABASE_URL": settings.database_url.get_secret_value(),
        "KTS_TOTP_KEYS": keys,
        "KTS_PUBLIC_ORIGIN": TEST_ORIGIN,
        "PYTHONIOENCODING": "utf-8",
        **(extra_env or {}),
    }
    return subprocess.run(  # noqa: S603  # the running interpreter with fixed arguments
        [sys.executable, "-m", "app.cli", *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=120,
        cwd=PROJECT_ROOT,
        env=env,
        check=False,
    )


def test_create_admin_prints_a_one_time_link(settings: Settings, engine: Engine) -> None:
    done = cli(settings, "create-admin", "--login", "Root.Admin", "--name", "Root Admin")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"{TEST_ORIGIN}/access/" in done.stdout
    with Session(engine) as db:
        user = db.scalars(select(User)).one()
        assert user.login == "root.admin" and user.password_hash is None
        assert db.scalars(select(AuthToken)).one().kind == "account_setup"
    again = cli(settings, "create-admin", "--login", "root.admin", "--name", "Again")
    assert again.returncode == 1


def test_end_sessions_signs_everybody_out(settings: Settings, engine: Engine, app: FastAPI) -> None:
    person = make_person(engine, app, "anna")
    client = other_client(app)
    sign_in(client, person)
    assert cli(settings, "end-sessions").returncode == 0
    assert client.get("/", follow_redirects=False).status_code == 303


def test_verify_mfa_secrets_reads_old_key_versions(
    settings: Settings, engine: Engine, app: FastAPI
) -> None:
    make_person(engine, app, "current")  # encrypted with t2, the current key
    old = make_person(engine, app, "older")
    ring = KeyRing.parse(TEST_TOTP_KEYS)
    with Session(engine) as db:
        user = db.get(User, old.id)
        assert user is not None and old.secret
        user.totp_secret_enc = ring.keys["t1"].encrypt(old.secret.encode()).decode()
        user.totp_key_id = "t1"  # a backup made before the rotation
        db.commit()
    both = cli(settings, "verify-mfa-secrets")
    assert both.returncode == 0 and "decrypted: 2; failed: 0" in both.stdout
    assert old.secret not in both.stdout
    # The old key version destroyed too early: the backup's secret no longer decrypts.
    current_only = TEST_TOTP_KEYS.split(",")[0]
    missing = cli(settings, "verify-mfa-secrets", keys=current_only)
    assert missing.returncode == 1 and "decrypted: 1; failed: 1" in missing.stdout


def test_reset_mfa_all_issues_enrolment_links(
    settings: Settings, engine: Engine, app: FastAPI
) -> None:
    person = make_person(engine, app, "anna")
    client = other_client(app)
    sign_in(client, person)
    done = cli(settings, "reset-mfa", "--all")
    assert done.returncode == 0
    assert done.stdout.startswith("anna\t" + TEST_ORIGIN + "/access/")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None and user.totp_secret_enc is None
        assert all(s.revoked_at is not None for s in db.scalars(select(UserSession)))
        assert db.scalars(
            select(AuditLog.action).where(AuditLog.action == "core.mfa_reset_all")
        ).one()
    assert client.get("/", follow_redirects=False).status_code == 303


def test_rotate_totp_key_reencrypts_with_the_current_key(
    settings: Settings, engine: Engine, app: FastAPI
) -> None:
    person = make_person(engine, app, "anna")  # under t2
    new_ring = f"t3:{new_key()},{TEST_TOTP_KEYS}"
    done = cli(settings, "rotate-totp-key", keys=new_ring)
    assert done.returncode == 0 and "under key t3: 1" in done.stdout
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None and user.totp_key_id == "t3"
        assert user.totp_secret_enc is not None
        assert KeyRing.parse(new_ring).decrypt(user.totp_secret_enc, "t3") == person.secret
    # With only the new key, every secret still decrypts.
    only_new = new_ring.split(",")[0]
    assert "failed: 0" in cli(settings, "verify-mfa-secrets", keys=only_new).stdout


def test_reset_mfa_all_also_clears_deactivated_accounts(
    settings: Settings, engine: Engine, app: FastAPI
) -> None:
    person = make_person(engine, app, "gone")
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        user.is_active = False
        db.commit()
    done = cli(settings, "reset-mfa", "--all")
    assert done.returncode == 0 and "gone" not in done.stdout  # no link for an inactive account
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None and user.totp_secret_enc is None


def test_rotation_keeps_an_open_enrolment(settings: Settings, engine: Engine, app: FastAPI) -> None:
    from app.core.auth import service
    from app.core.auth.models import SessionState
    from app.core.auth.service import SessionPolicy

    person = make_person(engine, app, "anna", with_totp=False)
    ring = KeyRing.parse(TEST_TOTP_KEYS)
    with Session(engine) as db:
        user = db.get(User, person.id)
        assert user is not None
        policy = SessionPolicy(idle=timedelta(minutes=30), absolute=timedelta(hours=12))
        record, _raw = service.start_session(db, user, SessionState.ENROLLMENT, None, None, policy)
        secret = service.begin_enrollment(record, ring)
        record_id = record.id
        db.commit()
    new_ring = f"t3:{new_key()},{TEST_TOTP_KEYS}"
    assert cli(settings, "rotate-totp-key", keys=new_ring).returncode == 0
    with Session(engine) as db:
        rotated = db.get(UserSession, record_id)
        assert rotated is not None and rotated.pending_totp_key_id == "t3"
        assert service.pending_secret(rotated, KeyRing.parse(new_ring)) == secret


def test_rotate_secret_key_reencrypts_integration_passwords(
    settings: Settings, engine: Engine
) -> None:
    """D-64: the integration key rotates like the TOTP key; only counts are printed."""
    from app.core.audit.journal import Actor
    from app.core.credentials import service as credentials
    from app.core.credentials.models import IntegrationCredential
    from app.core.security.secret_box import SecretBox
    from tests.conftest import TEST_SECRET_KEYS

    marker = "Rotate-Marker-77"
    with Session(engine) as db:
        credentials.replace(
            db,
            SecretBox.parse(TEST_SECRET_KEYS),
            Actor(user_id=None, login="test"),
            "demo",
            credentials.Credentials("1", "reader", marker),
        )
        db.commit()
    env = {"KTS_SECRET_KEYS": f"s3:{new_key()},{TEST_SECRET_KEYS}"}
    done = cli(settings, "rotate-secret-key", extra_env=env)
    assert done.returncode == 0, done.stderr
    assert "under key s3: 1" in done.stdout and marker not in done.stdout + done.stderr
    with Session(engine) as db:
        row = db.scalars(select(IntegrationCredential)).one()
        assert row.key_id == "s3"
        assert SecretBox.parse(env["KTS_SECRET_KEYS"]).decrypt(row.secret_enc or "", "s3") == marker
    only_new = {"KTS_SECRET_KEYS": env["KTS_SECRET_KEYS"].split(",")[0]}
    checked = cli(settings, "verify-secrets", extra_env=only_new)
    assert checked.returncode == 0 and "decrypted: 1; failed: 0" in checked.stdout
    wrong = cli(settings, "verify-secrets", extra_env={"KTS_SECRET_KEYS": f"s3:{new_key()}"})
    assert wrong.returncode == 1 and "decrypted: 0; failed: 1" in wrong.stdout
    missing = cli(settings, "verify-secrets", extra_env={"KTS_SECRET_KEYS": ""})
    assert missing.returncode == 1
