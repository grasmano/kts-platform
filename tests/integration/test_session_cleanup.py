"""Ended sessions and one-time links leave the database once a day (Gate 5, slice 8; ARCHITECTURE
§7 ``core.cleanup_sessions``; SECURITY_BASELINE §16): a session keeps the address and browser it
was opened from. Live ones and those ended within ``KEEP`` stay; the user's last sign-in, kept on
the user row, stays too."""

import secrets
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.core.auth import cleanup
from app.core.auth.models import AuthToken, SessionState, TokenKind, User, UserSession
from app.core.jobs import JobRun, JobStatus, Worker
from app.core.types import utc_now
from app.worker import build_registry
from tests.integration.conftest import make_person

pytestmark = pytest.mark.db

DAY = timedelta(days=1)


def add_session(
    db: Session, user_id: int, name: str, expires: datetime, revoked: datetime | None = None
) -> None:
    db.add(
        UserSession(
            token_hash=secrets.token_hex(32),
            user_id=user_id,
            state=SessionState.ACTIVE.value,
            csrf_token=secrets.token_hex(32),
            expires_at=expires,
            revoked_at=revoked,
            ip="192.0.2.10",
            user_agent=name,
        )
    )


def add_link(db: Session, user_id: int, reason: str, expires: datetime) -> None:
    db.add(
        AuthToken(
            user_id=user_id,
            kind=TokenKind.PASSWORD_RESET.value,
            token_hash=secrets.token_hex(32),
            reason=reason,
            expires_at=expires,
        )
    )


def seed(engine: Engine, app: FastAPI) -> int:
    person = make_person(engine, app, "anna")
    now = utc_now()
    keep = cleanup.KEEP
    with Session(engine) as db:
        db.execute(
            update(User)
            .where(User.id == person.id)
            .values(last_login_at=now - 90 * DAY, last_login_ip="192.0.2.10")
        )
        add_session(db, person.id, "live", now + DAY)
        add_session(db, person.id, "expired-recently", now - keep + DAY)
        add_session(db, person.id, "expired-long-ago", now - keep - DAY)
        add_session(db, person.id, "revoked-recently", now + DAY, revoked=now - keep + DAY)
        add_session(db, person.id, "revoked-long-ago", now + DAY, revoked=now - keep - DAY)
        add_link(db, person.id, "open", now + DAY)
        add_link(db, person.id, "expired-recently", now - keep + DAY)
        add_link(db, person.id, "expired-long-ago", now - keep - DAY)
        db.commit()
    return person.id


def remaining(engine: Engine) -> tuple[list[str], list[str]]:
    with Session(engine) as db:
        sessions = db.scalars(select(UserSession.user_agent).order_by(UserSession.id)).all()
        links = db.scalars(select(AuthToken.reason).order_by(AuthToken.id)).all()
    return [str(name) for name in sessions], [str(reason) for reason in links]


def test_only_what_ended_long_ago_goes(engine: Engine, app: FastAPI) -> None:
    user_id = seed(engine, app)
    with Session(engine) as db:
        assert cleanup.remove_ended(db) == (2, 1)
        db.commit()
    assert remaining(engine) == (
        ["live", "expired-recently", "revoked-recently"],
        ["open", "expired-recently"],
    )
    with Session(engine) as db:
        user = db.get(User, user_id)
        assert user is not None and user.last_login_ip == "192.0.2.10"


def test_the_schedule_queues_a_cleanup_once_a_day(engine: Engine) -> None:
    with Session(engine) as db:
        first = cleanup.tick(db)
        assert first is not None
        assert cleanup.tick(db) is None
        assert cleanup.tick(db, utc_now() + timedelta(hours=23)) is None
        db.execute(
            update(JobRun)
            .where(JobRun.id == first)
            .values(
                status=JobStatus.SUCCEEDED.value, queued_at=utc_now() - DAY - timedelta(minutes=1)
            )
        )
        later = cleanup.tick(db)
        assert later is not None and later != first
        db.rollback()


def test_the_worker_cleans_up_as_the_application_login(
    app_engine: Engine, engine: Engine, app: FastAPI
) -> None:
    seed(engine, app)
    with Session(engine) as db:
        assert cleanup.tick(db) is not None
        db.commit()
    assert Worker(app_engine, build_registry()).run_once() is True
    with Session(engine) as db:
        job = db.scalars(select(JobRun).where(JobRun.job_type == cleanup.JOB)).one()
    assert job.status == JobStatus.SUCCEEDED.value
    assert remaining(engine) == (
        ["live", "expired-recently", "revoked-recently"],
        ["open", "expired-recently"],
    )
