"""Credentials of integrations (D-64, D-59, SECURITY_BASELINE §6).

One row per version of an integration's credentials. Exactly one version may be ``active``: the
one the synchronisation uses. A new version becomes active only after its connection check
passed; the version it replaces turns ``superseded`` and loses its encrypted password, so old
passwords are not kept. The account and the user name are not secrets and are shown; the
password is stored only encrypted (``secret_enc`` with the ``key_id`` of ``KTS_SECRET_KEYS``).

The rights mark belongs to a version (D-59): ``development`` lets the scheduler run outside
production on an account whose rights are not checked, ``verified`` records that the rights were
checked (read only) and is required in production. A new version starts without a mark.
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import CORE_SCHEMA, Base
from app.core.types import UTCDateTime, utc_now


class CredentialStatus(StrEnum):
    ACTIVE = "active"
    SUPERSEDED = "superseded"
    REMOVED = "removed"


class RightsMark(StrEnum):
    NONE = "none"
    DEVELOPMENT = "development"  # rights not checked; enough outside production (D-59)
    VERIFIED = "verified"  # read-only rights checked; required in production (D-48)


class IntegrationCredential(Base):
    __tablename__ = "integration_credential"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'superseded', 'removed')", name="status_known"),
        CheckConstraint(
            "rights_mark IN ('none', 'development', 'verified')", name="rights_mark_known"
        ),
        # A password is held by the active version only.
        CheckConstraint(
            "(status = 'active') = (secret_enc IS NOT NULL AND key_id IS NOT NULL)",
            name="secret_only_when_active",
        ),
        UniqueConstraint("integration", "version"),
        Index(
            "uq_integration_credential_active",
            "integration",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        {"schema": CORE_SCHEMA},
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    integration: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(16))
    account: Mapped[str] = mapped_column(String(64))
    username: Mapped[str] = mapped_column(String(128))
    secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    key_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), default=utc_now)
    created_by_user_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    created_by_login: Mapped[str] = mapped_column(String(72))
    checked_at: Mapped[datetime] = mapped_column(UTCDateTime())
    ended_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    rights_mark: Mapped[str] = mapped_column(String(16), default=RightsMark.NONE.value)
    rights_marked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    rights_marked_by_login: Mapped[str | None] = mapped_column(String(72), nullable=True)
