"""Authentication use cases (SECURITY_BASELINE §3-§5, §3.1, D-54).

Rules kept here, not in the web layer:
- No path signs a user in with a password alone: a second factor (TOTP or a recovery code) or a
  one-time link from an administrator (account setup, MFA reset) is always required.
- Five consecutive failures lock the account for 15 minutes; at most 20 authentication attempts
  per IP a minute, counted across every form that checks a credential.
- Every change of password, second factor or permissions ends the user's other sessions.

Concurrency: every credential check first locks the user row (``SELECT ... FOR UPDATE``), so
two parallel requests cannot both accept one TOTP step, both lose a failure count, or both pass
a lock. One-time links are locked the same way; a recovery code is spent by a single
``UPDATE ... RETURNING``. The per-IP quota is reserved in its own committed transaction under an
advisory lock, before the credential is looked at.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.auth.models import (
    AuthToken,
    LoginAttempt,
    RateEvent,
    RecoveryCode,
    Role,
    RolePermission,
    SessionState,
    TokenKind,
    User,
    UserRole,
    UserSession,
)
from app.core.db import session_scope
from app.core.security import passwords, tokens, totp
from app.core.types import utc_now

LOCK_AFTER_FAILURES: Final = 5
LOCK_DURATION: Final = timedelta(minutes=15)
IP_ATTEMPTS_PER_MINUTE: Final = 20
TOKEN_LIFETIME: Final = timedelta(hours=24)
PENDING_SESSION_LIFETIME: Final = timedelta(minutes=10)
TOUCH_EVERY: Final = timedelta(seconds=60)
LOGIN_PATTERN: Final = re.compile(r"^[a-z0-9][a-z0-9._-]{1,63}$")


class InvalidLogin(ValueError):
    pass


class UnknownRole(ValueError):
    pass


def normalise_login(login: str) -> str:
    value = login.strip().lower()
    if not LOGIN_PATTERN.fullmatch(value):
        raise InvalidLogin(login)
    return value


@dataclass(frozen=True)
class SessionPolicy:
    idle: timedelta
    absolute: timedelta


# --- users and roles


def find_user(db: Session, login: str, *, lock: bool = False) -> User | None:
    try:
        value = normalise_login(login)
    except InvalidLogin:
        return None
    query = select(User).where(User.login == value)
    if lock:
        query = query.with_for_update()
    return db.scalars(query).first()


def lock_user(db: Session, user_id: int) -> User | None:
    """The user row, locked for this transaction and re-read from the database."""
    return db.get(User, user_id, with_for_update=True, populate_existing=True)


def _links_key(user_id: int) -> int:
    """A 64-bit advisory lock key for the links of one user: the full BIGINT id range fits, and
    the namespace keeps it apart from the per-IP quota keys."""
    digest = hashlib.sha256(f"kts.auth.links:{user_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def lock_user_links(db: Session, user_id: int) -> None:
    """Serialise everything that issues or uses a one-time link of this user, until the
    transaction ends. Taken first, before any row: a link issued by a parallel reset after this
    request started is then never locked crosswise with it (row locks alone cannot cover a
    token that did not exist yet). Order everywhere: this lock, tokens, user, sessions."""
    db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _links_key(user_id)})


def lock_for_token_change(db: Session, user_id: int) -> User | None:
    """Before issuing a one-time link (which cancels the user's unused ones): the user's link
    lock, the unused tokens, then the user — the order of a request using a link
    (``lock_token_for_use``). Sessions come after the user."""
    lock_user_links(db, user_id)
    db.scalars(
        select(AuthToken.id)
        .where(AuthToken.user_id == user_id, AuthToken.used_at.is_(None))
        .order_by(AuthToken.id)
        .with_for_update()
    ).all()
    return lock_user(db, user_id)


def permissions_for(db: Session, user_id: int) -> frozenset[str]:
    rows = db.scalars(
        select(RolePermission.permission)
        .join(UserRole, UserRole.role_id == RolePermission.role_id)
        .where(UserRole.user_id == user_id)
    ).all()
    return frozenset(rows)


def role_keys_for(db: Session, user_id: int) -> list[str]:
    return sorted(
        db.scalars(
            select(Role.key)
            .join(UserRole, UserRole.role_id == Role.id)
            .where(UserRole.user_id == user_id)
        ).all()
    )


def all_roles(db: Session) -> list[Role]:
    return list(db.scalars(select(Role).order_by(Role.module, Role.key)).all())


def resolve_roles(db: Session, role_keys: list[str]) -> list[Role]:
    wanted = sorted(set(role_keys))
    roles = list(db.scalars(select(Role).where(Role.key.in_(wanted))).all())
    if len(roles) != len(wanted):
        raise UnknownRole(",".join(wanted))
    return roles


def set_roles(db: Session, actor: Actor, user: User, role_keys: list[str]) -> bool:
    """Replace the user's roles. A change ends the user's sessions (S04)."""
    roles = resolve_roles(db, role_keys)
    before = role_keys_for(db, user.id)
    wanted = sorted(role.key for role in roles)
    if before == wanted:
        return False
    db.execute(delete(UserRole).where(UserRole.user_id == user.id))
    db.add_all([UserRole(user_id=user.id, role_id=role.id) for role in roles])
    db.flush()
    revoke_sessions(db, user.id)
    journal.write(
        db,
        actor,
        module="core",
        action="users.roles_changed",
        object_type="user",
        object_id=user.id,
        details={"before": before, "after": wanted},
    )
    return True


def create_user(
    db: Session, actor: Actor, login: str, display_name: str, role_keys: list[str]
) -> tuple[User, str]:
    """A new user without a password; returns the one-time account-setup link token.

    Roles are resolved before anything is written, so an unknown role creates nothing.
    """
    value = normalise_login(login)
    roles = resolve_roles(db, role_keys)
    user = User(
        login=value,
        display_name=display_name.strip()[:128],
        is_active=True,
        failed_attempts=0,
        failures_since_login=0,
    )
    db.add(user)
    db.flush()
    db.add_all([UserRole(user_id=user.id, role_id=role.id) for role in roles])
    journal.write(
        db,
        actor,
        module="core",
        action="users.created",
        object_type="user",
        object_id=user.id,
        details={"roles": sorted(role.key for role in roles)},
    )
    raw = issue_token(db, actor, user, TokenKind.ACCOUNT_SETUP, reason=None)
    return user, raw


# --- one-time tokens


class TokenState(StrEnum):
    VALID = "valid"
    UNKNOWN = "unknown"
    USED = "used"
    EXPIRED = "expired"
    INACTIVE_USER = "inactive_user"


def issue_token(db: Session, actor: Actor, user: User, kind: TokenKind, reason: str | None) -> str:
    """A one-time link token, 24 h. Earlier unused tokens of the user are cancelled."""
    now = utc_now()
    db.execute(
        update(AuthToken)
        .where(AuthToken.user_id == user.id, AuthToken.used_at.is_(None))
        .values(used_at=now)
    )
    raw = tokens.new_token()
    expires = now + TOKEN_LIFETIME
    db.add(
        AuthToken(
            user_id=user.id,
            kind=kind.value,
            token_hash=tokens.digest(raw),
            created_by_user_id=actor.user_id,
            reason=(reason or "")[:256] or None,
            created_at=now,
            expires_at=expires,
        )
    )
    journal.write(
        db,
        actor,
        module="core",
        action="auth.token_issued",
        object_type="user",
        object_id=user.id,
        details={"kind": kind.value, "reason": reason, "expires_at": expires.isoformat()},
    )
    return raw


def inspect_token(db: Session, raw: str, *, lock: bool) -> tuple[AuthToken | None, TokenState]:
    """The token and its state. With ``lock``, the row is locked until the transaction ends, so
    of two parallel submissions only the first can use it; the second then sees it used."""
    if not raw or len(raw) > 128:
        return None, TokenState.UNKNOWN
    query = select(AuthToken).where(AuthToken.token_hash == tokens.digest(raw))
    if lock:
        # Re-read under the lock: an earlier unlocked read may have left an older state.
        query = query.with_for_update().execution_options(populate_existing=True)
    found = db.scalars(query).first()
    if found is None:
        return None, TokenState.UNKNOWN
    if found.used_at is not None:
        return found, TokenState.USED
    if found.expires_at <= utc_now():
        return found, TokenState.EXPIRED
    user = db.get(User, found.user_id)
    if user is None or not user.is_active:
        return found, TokenState.INACTIVE_USER
    return found, TokenState.VALID


def lock_token_for_use(db: Session, raw: str) -> tuple[AuthToken | None, TokenState]:
    """The token for a submission, locked: first the user's link lock (``lock_user_links``),
    then the token row. Of two parallel submissions only the first can use it."""
    found, _state = inspect_token(db, raw, lock=False)
    if found is not None:
        lock_user_links(db, found.user_id)
    return inspect_token(db, raw, lock=True)


def consume_token(token: AuthToken) -> None:
    token.used_at = utc_now()


# --- rate limit, lockout


def _ip_key(ip: str) -> int:
    digest = hashlib.sha256(f"kts.auth.ip:{ip}".encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


def reserve_ip_attempt(factory: sessionmaker[Session], ip: str) -> bool:
    """Reserve one authentication attempt for the IP; False when the minute's quota is used.

    Runs in its own transaction, committed before the credential is checked, under an advisory
    lock per IP, so parallel requests at the limit cannot all pass.
    """
    now = utc_now()
    with session_scope(factory) as db:
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _ip_key(ip)})
        count = db.scalar(
            select(func.count())
            .select_from(LoginAttempt)
            .where(LoginAttempt.ip == ip, LoginAttempt.at >= now - timedelta(minutes=1))
        )
        if (count or 0) >= IP_ATTEMPTS_PER_MINUTE:
            return False
        db.add(LoginAttempt(ip=ip, at=now))
        # Attempts older than an hour are not needed for the limit.
        db.execute(delete(LoginAttempt).where(LoginAttempt.at < now - timedelta(hours=1)))
    return True


def reserve_action(
    factory: sessionmaker[Session], scope: str, subject: str, per_minute: int
) -> bool:
    """Reserve one action of ``scope`` for ``subject``; False when the minute's quota is used.

    As ``reserve_ip_attempt``: its own transaction under an advisory lock per scope and subject,
    so parallel requests at the limit cannot all pass (CORE-03: rate limit of uploads).
    """
    now = utc_now()
    digest = hashlib.sha256(f"kts.rate:{scope}:{subject}".encode()).digest()
    with session_scope(factory) as db:
        db.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": int.from_bytes(digest[:8], "big", signed=True)},
        )
        count = db.scalar(
            select(func.count())
            .select_from(RateEvent)
            .where(
                RateEvent.scope == scope,
                RateEvent.subject == subject,
                RateEvent.at >= now - timedelta(minutes=1),
            )
        )
        if (count or 0) >= per_minute:
            return False
        db.add(RateEvent(scope=scope, subject=subject, at=now))
        # Events older than an hour are not needed for the limit.
        db.execute(
            delete(RateEvent).where(
                RateEvent.scope == scope,
                RateEvent.subject == subject,
                RateEvent.at < now - timedelta(hours=1),
            )
        )
    return True


def is_locked(user: User) -> bool:
    return user.locked_until is not None and user.locked_until > utc_now()


def register_failure(db: Session, actor: Actor, user: User) -> None:
    """Count a failed credential check. The caller holds the user row lock."""
    now = utc_now()
    user.failed_attempts += 1
    user.failures_since_login += 1
    user.last_failed_at = now
    if user.failed_attempts >= LOCK_AFTER_FAILURES:
        user.locked_until = now + LOCK_DURATION
        user.failed_attempts = 0
        journal.write(
            db,
            actor,
            module="core",
            action="auth.locked",
            outcome="failure",
            object_type="user",
            object_id=user.id,
            details={"until": user.locked_until.isoformat()},
        )


def register_success(user: User) -> None:
    """A credential check passed: the run of consecutive failures (the lock counter) ends.
    The failures shown to the user since the last login (D-54) are kept. Only checks inside a
    signed-in or second-factor step call this; a correct password alone does not."""
    user.failed_attempts = 0


def unlock(db: Session, actor: Actor, user: User) -> None:
    user.locked_until = None
    user.failed_attempts = 0
    journal.write(
        db, actor, module="core", action="users.unlocked", object_type="user", object_id=user.id
    )


# --- sessions


def start_session(
    db: Session,
    user: User,
    state: SessionState,
    ip: str | None,
    user_agent: str | None,
    policy: SessionPolicy,
) -> tuple[UserSession, str]:
    now = utc_now()
    raw = tokens.new_token()
    lifetime = policy.absolute if state is SessionState.ACTIVE else PENDING_SESSION_LIFETIME
    record = UserSession(
        token_hash=tokens.digest(raw),
        user_id=user.id,
        state=state.value,
        csrf_token=tokens.new_token(),
        created_at=now,
        last_seen_at=now,
        expires_at=now + lifetime,
        ip=ip,
        user_agent=(user_agent or "")[:256] or None,
        failures_before_login=0,
    )
    db.add(record)
    db.flush()
    return record, raw


def load_session(db: Session, raw: str | None, policy: SessionPolicy) -> UserSession | None:
    if not raw or len(raw) > 128:
        return None
    record = db.scalars(
        select(UserSession).where(UserSession.token_hash == tokens.digest(raw))
    ).first()
    if record is None or record.revoked_at is not None:
        return None
    now = utc_now()
    if record.expires_at <= now or record.last_seen_at + policy.idle <= now:
        record.revoked_at = now
        return None
    return record


def relock_session(db: Session, record: UserSession, raw: str | None) -> UserSession | None:
    """The request's session, locked and re-read; None when a parallel request already changed
    it (rotated its token, revoked it). Lock order everywhere: the user row, then the session."""
    fresh = db.get(UserSession, record.id, with_for_update=True, populate_existing=True)
    if fresh is None or fresh.revoked_at is not None or not raw:
        return None
    if not tokens.same(fresh.token_hash, tokens.digest(raw)):
        return None
    return fresh


def touch(record: UserSession) -> None:
    now = utc_now()
    if now - record.last_seen_at >= TOUCH_EVERY:
        record.last_seen_at = now


def rotate(
    record: UserSession, state: SessionState, policy: SessionPolicy, *, extend: bool = True
) -> str:
    """A new token and CSRF token (SECURITY §4): at sign-in and after a password or factor
    change. ``extend=False`` keeps the absolute expiry (a change inside an open session)."""
    now = utc_now()
    raw = tokens.new_token()
    record.token_hash = tokens.digest(raw)
    record.csrf_token = tokens.new_token()
    record.state = state.value
    record.last_seen_at = now
    if extend and state is SessionState.ACTIVE:
        record.expires_at = now + policy.absolute
    return raw


def revoke_sessions(db: Session, user_id: int, except_id: int | None = None) -> int:
    conditions = [UserSession.user_id == user_id, UserSession.revoked_at.is_(None)]
    if except_id is not None:
        conditions.append(UserSession.id != except_id)
    result = db.execute(update(UserSession).where(*conditions).values(revoked_at=utc_now()))
    return int(getattr(result, "rowcount", 0) or 0)


def active_sessions(db: Session, user_id: int, policy: SessionPolicy) -> list[UserSession]:
    now = utc_now()
    rows = db.scalars(
        select(UserSession)
        .where(
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
            UserSession.state == SessionState.ACTIVE.value,
            UserSession.expires_at > now,
            UserSession.last_seen_at > now - policy.idle,
        )
        .order_by(UserSession.last_seen_at.desc())
    ).all()
    return list(rows)


# --- second factor


def verify_totp(user: User, code: str, keyring: totp.KeyRing) -> bool:
    """The caller holds the user row lock: the accepted step is recorded before anyone else
    can check the same code."""
    if not user.totp_secret_enc or not user.totp_key_id:
        return False
    secret = keyring.decrypt(user.totp_secret_enc, user.totp_key_id)
    step = totp.matching_step(secret, code.strip(), user.totp_last_step)
    if step < 0:
        return False
    user.totp_last_step = step
    return True


def issue_recovery_codes(db: Session, user: User) -> list[str]:
    codes = totp.new_recovery_codes()
    db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    db.add_all(
        [
            RecoveryCode(user_id=user.id, code_hash=tokens.digest(totp.normalise_recovery_code(c)))
            for c in codes
        ]
    )
    return codes


def use_recovery_code(db: Session, user: User, code: str) -> bool:
    """Spend a recovery code atomically: of two parallel uses only one changes the row."""
    normalised = totp.normalise_recovery_code(code)
    if len(normalised) != 10 or not normalised.isascii():
        return False
    spent = db.execute(
        update(RecoveryCode)
        .where(
            RecoveryCode.user_id == user.id,
            RecoveryCode.code_hash == tokens.digest(normalised),
            RecoveryCode.used_at.is_(None),
        )
        .values(used_at=utc_now())
        .returning(RecoveryCode.id)
    ).first()
    return spent is not None


def clear_second_factor(db: Session, user: User) -> None:
    user.totp_secret_enc = None
    user.totp_key_id = None
    user.totp_last_step = None
    db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))


def begin_enrollment(record: UserSession, keyring: totp.KeyRing) -> str:
    secret = totp.new_secret()
    record.pending_totp_enc, record.pending_totp_key_id = keyring.encrypt(secret)
    return secret


def pending_secret(record: UserSession, keyring: totp.KeyRing) -> str | None:
    if not record.pending_totp_enc or not record.pending_totp_key_id:
        return None
    return keyring.decrypt(record.pending_totp_enc, record.pending_totp_key_id)


def confirm_enrollment(
    db: Session, actor: Actor, record: UserSession, user: User, code: str, keyring: totp.KeyRing
) -> list[str] | None:
    """Make the pending secret the user's TOTP; returns new recovery codes, or None."""
    secret = pending_secret(record, keyring)
    if secret is None:
        return None
    step = totp.matching_step(secret, code.strip(), None)
    if step < 0:
        return None
    register_success(user)
    user.totp_secret_enc, user.totp_key_id = keyring.encrypt(secret)
    user.totp_last_step = step
    record.pending_totp_enc = None
    record.pending_totp_key_id = None
    codes = issue_recovery_codes(db, user)
    revoke_sessions(db, user.id, except_id=record.id)
    journal.write(
        db,
        actor,
        module="core",
        action="auth.mfa_enrolled",
        object_type="user",
        object_id=user.id,
        details={"method": "totp"},
    )
    journal.write(
        db,
        actor,
        module="core",
        action="auth.recovery_codes_issued",
        object_type="user",
        object_id=user.id,
        details={"count": len(codes)},
    )
    return codes


# --- password


def set_password(db: Session, user: User, password: str) -> None:
    user.password_hash = passwords.hash_password(password)
    user.updated_at = utc_now()


def check_password(user: User | None, password: str) -> bool:
    ok = passwords.verify_password(user.password_hash if user else None, password)
    return ok and user is not None and user.is_active


def refresh_hash_if_needed(user: User, password: str) -> None:
    if user.password_hash and passwords.needs_rehash(user.password_hash):
        user.password_hash = passwords.hash_password(password)


# --- completing a login


def complete_login(
    db: Session,
    actor: Actor,
    record: UserSession,
    user: User,
    method: str,
    policy: SessionPolicy,
    state: SessionState = SessionState.ACTIVE,
) -> str:
    """Second factor accepted: remember the previous login (D-54), rotate the token."""
    now = utc_now()
    record.previous_login_at = user.last_login_at
    record.previous_login_ip = user.last_login_ip
    record.failures_before_login = user.failures_since_login
    record.mfa_at = now
    user.last_login_at = now
    user.last_login_ip = record.ip
    user.failures_since_login = 0
    user.failed_attempts = 0
    raw = rotate(record, state, policy)
    journal.write(
        db,
        actor,
        module="core",
        action="auth.login",
        object_type="user",
        object_id=user.id,
        details={"method": method},
    )
    return raw


def last_login_view(record: UserSession) -> tuple[datetime | None, str | None, int]:
    return record.previous_login_at, record.previous_login_ip, record.failures_before_login
