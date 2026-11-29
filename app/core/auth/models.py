"""Users, roles, sessions, one-time tokens and recovery codes (SECURITY_BASELINE §3-§5, D-54).

Secrets never stored in clear: passwords as argon2id hashes, session and one-time tokens and
recovery codes as SHA-256 of high-entropy random values, TOTP secrets encrypted with a versioned
key (``totp_key_id``).
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import CORE_SCHEMA, Base
from app.core.types import UTCDateTime, utc_now


class SessionState(StrEnum):
    # Password accepted, second factor still due.
    PENDING_MFA = "pending_mfa"
    # Signed in by a one-time token or a recovery code: a new TOTP must be enrolled first.
    ENROLLMENT = "enrollment"
    ACTIVE = "active"


class TokenKind(StrEnum):
    ACCOUNT_SETUP = "account_setup"  # new user: set a password, then enrol TOTP
    PASSWORD_RESET = "password_reset"  # noqa: S105  # a token kind, not a password
    MFA_ENROLLMENT = "mfa_enrollment"  # admin MFA reset: password, then enrol a new TOTP


class User(Base):
    __tablename__ = "app_user"
    __table_args__ = ({"schema": CORE_SCHEMA},)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    login: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(128))
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    totp_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # The last accepted TOTP time step: a code is never accepted twice (replay).
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_login_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    last_failed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    failures_since_login: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class Role(Base):
    __tablename__ = "role"
    __table_args__ = ({"schema": CORE_SCHEMA},)

    id: Mapped[int] = mapped_column(Integer, Identity(), primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True)
    module: Mapped[str] = mapped_column(String(32))


class RolePermission(Base):
    __tablename__ = "role_permission"
    __table_args__ = ({"schema": CORE_SCHEMA},)

    role_id: Mapped[int] = mapped_column(
        ForeignKey(f"{CORE_SCHEMA}.role.id", ondelete="CASCADE"), primary_key=True
    )
    permission: Mapped[str] = mapped_column(String(64), primary_key=True)


class UserRole(Base):
    __tablename__ = "user_role"
    __table_args__ = ({"schema": CORE_SCHEMA},)

    user_id: Mapped[int] = mapped_column(
        ForeignKey(f"{CORE_SCHEMA}.app_user.id", ondelete="CASCADE"), primary_key=True
    )
    role_id: Mapped[int] = mapped_column(
        ForeignKey(f"{CORE_SCHEMA}.role.id", ondelete="CASCADE"), primary_key=True
    )


class UserSession(Base):
    __tablename__ = "user_session"
    __table_args__ = (
        CheckConstraint("state IN ('pending_mfa', 'enrollment', 'active')", name="state_known"),
        Index("ix_user_session_user_id", "user_id"),
        {"schema": CORE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey(f"{CORE_SCHEMA}.app_user.id", ondelete="CASCADE")
    )
    state: Mapped[str] = mapped_column(String(16))
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    mfa_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(256), nullable=True)
    # A TOTP secret being enrolled, encrypted like the confirmed one.
    pending_totp_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    pending_totp_key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # What the user is shown after signing in (D-54): the previous login and failures since.
    previous_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    previous_login_ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    failures_before_login: Mapped[int] = mapped_column(Integer, default=0)


class AuthToken(Base):
    __tablename__ = "auth_token"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('account_setup', 'password_reset', 'mfa_enrollment')", name="kind_known"
        ),
        {"schema": CORE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey(f"{CORE_SCHEMA}.app_user.id", ondelete="CASCADE")
    )
    kind: Mapped[str] = mapped_column(String(16))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    reason: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime())
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class RecoveryCode(Base):
    __tablename__ = "recovery_code"
    __table_args__ = (
        UniqueConstraint("user_id", "code_hash", name="uq_recovery_code_user_hash"),
        {"schema": CORE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey(f"{CORE_SCHEMA}.app_user.id", ondelete="CASCADE")
    )
    code_hash: Mapped[str] = mapped_column(String(64))
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)


class RateEvent(Base):
    """One row per rate-limited action of a signed-in person, other than sign-in: an upload
    (CORE-03). ``scope`` names the action, ``subject`` the person (user id)."""

    __tablename__ = "rate_event"
    __table_args__ = (
        Index("ix_rate_event_scope_subject_at", "scope", "subject", "at"),
        {"schema": CORE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    scope: Mapped[str] = mapped_column(String(32))
    subject: Mapped[str] = mapped_column(String(64))
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)


class LoginAttempt(Base):
    """One row per sign-in attempt, for the per-IP rate limit (SECURITY_BASELINE §3)."""

    __tablename__ = "login_attempt"
    __table_args__ = (
        Index("ix_login_attempt_ip_at", "ip", "at"),
        {"schema": CORE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    ip: Mapped[str] = mapped_column(String(45))
    at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
