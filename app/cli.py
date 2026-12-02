"""Administrative commands on the server. Run: ``python -m app.cli <command>``.

- ``migrate`` — apply database migrations.
- ``create-admin --login L --name N`` — the first administrator: prints a one-time setup link
  (the password is chosen by the person through the link, never typed into the terminal).
- ``end-sessions`` — end every session of every user.
- ``verify-mfa-secrets`` — decrypt every TOTP secret; prints only counts (S14, SECURITY §14).
- ``reset-mfa --all`` — emergency: invalidate all TOTP secrets and recovery codes, end sessions,
  print one enrolment link per user (SECURITY §3, lost key).
- ``rotate-totp-key`` — after a new key is put first in ``KTS_TOTP_KEYS``: re-encrypt every TOTP
  secret with it. Old key versions stay in the offline copies until dependent backups expire
  (SECURITY §6.1).
- ``verify-secrets`` — decrypt every stored integration password; prints only counts (D-64).
- ``rotate-secret-key`` — after a new key is put first in ``KTS_SECRET_KEYS``: re-encrypt every
  stored integration password with it (D-64, SECURITY §6).
- ``erply-sample-check`` — compare stock, reserve and open order rows with Erply, read only;
  prints counts only (E06).
- ``sp-forecast-quality [--dates N] [--step W] [--out file]`` — the forecast quality report of
  Supply Planner (SUP-16, D-50).

A failing command exits with code 1 and logs through ``SafeFormatter``: exception text, which
may carry a host or a URL, is never printed.
"""

import argparse
import logging
import sys
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit import journal
from app.core.audit.journal import Actor
from app.core.auth import service
from app.core.auth.models import TokenKind, User, UserSession
from app.core.config import Settings, get_settings
from app.core.credentials import service as credentials
from app.core.db import create_db_engine, create_session_factory, session_scope, upgrade_database
from app.core.errors import AppError
from app.core.logging import configure_logging
from app.core.security.secret_box import SecretBox
from app.core.security.totp import KeyRing
from app.core.types import utc_now
from app.integrations import erply
from app.integrations.erply import sample_check
from app.integrations.erply.client import ErplyClient
from app.integrations.erply.sync import jobs as erply_jobs
from app.modules import logistics_audit, supply_planner
from app.modules.logistics_audit import rates_cli, tariff_cli

logger = logging.getLogger(__name__)
CLI_ACTOR = Actor(user_id=None, login="system:cli")
MFA_CHECKED = "core.mfa_secrets_checked"  # journal action of the TOTP key commands


def migrate(settings: Settings) -> None:
    engine = create_db_engine(settings, "migrate")
    try:
        upgrade_database(engine)
    finally:
        engine.dispose()


def with_session(settings: Settings, work: Callable[[Session], None]) -> None:
    engine = create_db_engine(settings, "worker")
    try:
        with session_scope(create_session_factory(engine)) as db:
            work(db)
    finally:
        engine.dispose()


def keyring(settings: Settings) -> KeyRing:
    if settings.totp_keys is None:
        raise RuntimeError("KTS_TOTP_KEYS is not set")
    return KeyRing.parse(settings.totp_keys.get_secret_value())


def secret_box(settings: Settings) -> SecretBox:
    spec = settings.secret_keys.get_secret_value().strip() if settings.secret_keys else ""
    if not spec:
        raise RuntimeError("KTS_SECRET_KEYS is not set")
    return SecretBox.parse(spec)


def verify_secrets(settings: Settings) -> int:
    box = secret_box(settings)
    counts: dict[str, int] = {}

    def work(factory: sessionmaker[Session]) -> None:
        counts.update(credentials.verify_all(factory, box))
        with session_scope(factory) as db:
            journal.write(
                db,
                CLI_ACTOR,
                module="core",
                action="core.integration_secrets_checked",
                details=counts,
            )

    with_factory(settings, work)
    print(f"Integration passwords decrypted: {counts['ok']}; failed: {counts['failed']}")
    return 0 if counts["failed"] == 0 else 1


def rotate_secret_key(settings: Settings) -> None:
    box = secret_box(settings)
    counts: dict[str, int] = {}

    def work(factory: sessionmaker[Session]) -> None:
        counts.update(credentials.rotate_all(factory, box))
        with session_scope(factory) as db:
            journal.write(
                db,
                CLI_ACTOR,
                module="core",
                action="core.integration_secrets_rotated",
                details=counts,
            )

    with_factory(settings, work)
    print(
        f"Integration passwords re-encrypted under key {box.current_id}: {counts['rotated']}; "
        f"already under it: {counts['current']}"
    )


def link(settings: Settings, raw: str) -> str:
    return f"{settings.public_origin.rstrip('/')}/access/{raw}"


def create_admin(settings: Settings, login: str, name: str) -> None:
    def work(db: Session) -> None:
        if service.find_user(db, login) is not None:
            print("A user with this login already exists.")
            raise SystemExit(1)
        user, raw = service.create_user(db, CLI_ACTOR, login, name, ["core.admin"])
        print(f"Administrator {user.login} created. One-time setup link (24 h):")
        print(link(settings, raw))

    with_session(settings, work)


def end_sessions(settings: Settings) -> None:
    def work(db: Session) -> None:
        result = db.execute(
            update(UserSession).where(UserSession.revoked_at.is_(None)).values(revoked_at=utc_now())
        )
        count = int(getattr(result, "rowcount", 0) or 0)
        journal.write(
            db,
            CLI_ACTOR,
            module="core",
            action="auth.session_ended",
            details={"scope": "everyone", "count": count},
        )
        print(f"Sessions ended: {count}")

    with_session(settings, work)


def verify_mfa_secrets(settings: Settings) -> int:
    ring = keyring(settings)
    counts = {"ok": 0, "failed": 0}

    def work(db: Session) -> None:
        users = db.scalars(select(User).where(User.totp_secret_enc.is_not(None))).all()
        for user in users:
            try:
                assert user.totp_secret_enc is not None and user.totp_key_id is not None
                ring.decrypt(user.totp_secret_enc, user.totp_key_id)
                counts["ok"] += 1
            except AppError:
                counts["failed"] += 1
        journal.write(db, CLI_ACTOR, module="core", action=MFA_CHECKED, details=counts)

    with_session(settings, work)
    print(f"TOTP secrets decrypted: {counts['ok']}; failed: {counts['failed']}")
    return 0 if counts["failed"] == 0 else 1


def with_factory(settings: Settings, work: Callable[[sessionmaker[Session]], None]) -> None:
    engine = create_db_engine(settings, "worker")
    try:
        work(create_session_factory(engine))
    finally:
        engine.dispose()


def rotate_totp_key(settings: Settings) -> None:
    """Re-encrypt every TOTP secret, and every secret of an enrolment in progress, with the
    current key.

    One short transaction per row, each holding a single row lock taken before the row is read:
    a parallel enrolment or re-binding is never overwritten with a secret read before it
    changed, and the command never holds one lock while waiting for another, so it cannot
    deadlock with a web request. A failure leaves the rows before it rotated; every key stays in
    the ring, so a rerun finishes the work.
    """
    ring = keyring(settings)
    idle = timedelta(minutes=settings.session_idle_minutes)
    counts = {"ok": 0, "failed": 0}

    def work(factory: sessionmaker[Session]) -> None:
        with factory() as db:
            user_ids = db.scalars(
                select(User.id).where(User.totp_secret_enc.is_not(None)).order_by(User.id)
            ).all()
            session_ids = db.scalars(
                select(UserSession.id)
                .where(UserSession.pending_totp_enc.is_not(None))
                .order_by(UserSession.id)
            ).all()
        for user_id in user_ids:
            with session_scope(factory) as db:
                user = db.get(User, user_id, with_for_update=True)
                if user is None or user.totp_secret_enc is None or user.totp_key_id is None:
                    continue
                if user.totp_key_id != ring.current_id:
                    secret = ring.decrypt(user.totp_secret_enc, user.totp_key_id)  # fails loudly
                    user.totp_secret_enc, user.totp_key_id = ring.encrypt(secret)
                counts["ok"] += 1
        # An enrolment opened by a one-time link cannot be restarted (the link is spent), so its
        # secret is re-encrypted. A session that can no longer be used — revoked, past its term
        # or idle too long, the conditions of sign-in — loses its pending secret instead.
        for session_id in session_ids:
            with session_scope(factory) as db:
                record = db.get(UserSession, session_id, with_for_update=True)
                if (
                    record is None
                    or record.pending_totp_enc is None
                    or record.pending_totp_key_id is None
                ):
                    continue
                now = utc_now()
                if (
                    record.revoked_at is not None
                    or record.expires_at <= now
                    or record.last_seen_at + idle <= now
                ):
                    record.pending_totp_enc = None
                    record.pending_totp_key_id = None
                elif record.pending_totp_key_id != ring.current_id:
                    secret = ring.decrypt(record.pending_totp_enc, record.pending_totp_key_id)
                    record.pending_totp_enc, record.pending_totp_key_id = ring.encrypt(secret)
        with session_scope(factory) as db:
            journal.write(db, CLI_ACTOR, module="core", action=MFA_CHECKED, details=counts)

    with_factory(settings, work)
    print(f"TOTP secrets now under key {ring.current_id}: {counts['ok']}")


def reset_mfa_all(settings: Settings) -> None:
    """Emergency reset after a lost key (SECURITY §3).

    Every account loses its factor, also deactivated ones: a later reactivation must not bring
    back a factor from before the reset. Links go only to active users.

    One transaction per user, locking in the order a web request with a one-time link uses:
    the user's unused tokens, the user, then the user's sessions. A link is printed only after
    its transaction committed. A failure leaves the users before it reset with valid links; a
    rerun resets everybody again and their earlier links are cancelled.
    """

    def work(factory: sessionmaker[Session]) -> None:
        with factory() as db:
            user_ids = db.scalars(select(User.id).order_by(User.login)).all()
        for user_id in user_ids:
            raw: str | None = None
            with session_scope(factory) as db:
                user = service.lock_for_token_change(db, user_id)
                if user is None:
                    continue
                login = user.login
                service.clear_second_factor(db, user)
                # Secrets of enrolments in progress go too: they are encrypted with the lost key.
                db.execute(
                    update(UserSession)
                    .where(
                        UserSession.user_id == user_id, UserSession.pending_totp_enc.is_not(None)
                    )
                    .values(pending_totp_enc=None, pending_totp_key_id=None)
                )
                service.revoke_sessions(db, user_id)
                # Journalled with the reset of this account, in its transaction: a stop between
                # two users leaves every reset done so far in the journal.
                journal.write(
                    db,
                    CLI_ACTOR,
                    module="core",
                    action="auth.mfa",
                    object_type="user",
                    object_id=user_id,
                    details={"reason": "emergency_reset", "method": "reset-mfa --all"},
                )
                if user.is_active:
                    raw = service.issue_token(
                        db, CLI_ACTOR, user, TokenKind.MFA_ENROLLMENT, reason="reset-mfa --all"
                    )
            if raw is not None:
                print(f"{login}\t{link(settings, raw)}")
        with session_scope(factory) as db:
            journal.write(
                db,
                CLI_ACTOR,
                module="core",
                action="core.mfa_reset_all",
                details={"count": len(user_ids)},
            )

    with_factory(settings, work)


def erply_sample_check(rest: list[str]) -> int:
    """E06: the working Erply credentials (with their rights mark) read through the shared
    throttle; only counts are printed."""
    configure_logging()
    settings = get_settings()

    def run() -> sample_check.Report:
        engine = create_db_engine(settings, "worker")
        try:
            factory = create_session_factory(engine)
            working = erply_jobs.load_credentials(
                factory, secret_box(settings), settings.environment
            )
            client = ErplyClient(
                working, before_request=erply_jobs.throttle(factory, working.account)
            )
            return sample_check.check(factory, client)
        finally:
            engine.dispose()

    try:
        return sample_check.main(rest, run)
    except SystemExit:
        raise
    except Exception as exc:
        logger.error("cli.command_failed", exc_info=exc)
        return 1


def sp_forecast_quality(rest: list[str]) -> int:
    """SUP-16, D-50: the forecast quality report of Supply Planner."""
    from app.modules.supply_planner.services import quality
    from app.modules.supply_planner.services.run import business_today

    configure_logging()
    settings = get_settings()
    engine = create_db_engine(settings, "worker")
    try:
        factory = create_session_factory(engine)
        return quality.main(rest, factory, business_today())
    except SystemExit:
        raise
    except Exception as exc:
        logger.error("cli.command_failed", exc_info=exc)
        return 1
    finally:
        engine.dispose()


# The error codes and texts of modules and integrations (D-06: the core imports no module).
logistics_audit.register()
supply_planner.register()
erply.register()

# Module commands: the rest of the command line goes to the module's own tool (WP3, audit §10.7).
MODULE_COMMANDS: dict[str, Callable[[list[str]], int]] = {
    "la-tariffs": lambda rest: tariff_cli.main(rest),
    "la-rates": lambda rest: rates_cli.main(rest),
    "erply-sample-check": erply_sample_check,
    "sp-forecast-quality": sp_forecast_quality,
}


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments and arguments[0] in MODULE_COMMANDS:
        return MODULE_COMMANDS[arguments[0]](arguments[1:])
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply database migrations up to head")
    admin = commands.add_parser("create-admin", help="create the first administrator")
    admin.add_argument("--login", required=True)
    admin.add_argument("--name", required=True)
    commands.add_parser("end-sessions", help="end every session of every user")
    commands.add_parser("verify-mfa-secrets", help="decrypt every TOTP secret, print counts")
    commands.add_parser("rotate-totp-key", help="re-encrypt TOTP secrets with the current key")
    commands.add_parser("verify-secrets", help="decrypt every integration password, print counts")
    commands.add_parser(
        "rotate-secret-key", help="re-encrypt integration passwords with the current key"
    )
    reset = commands.add_parser("reset-mfa", help="emergency reset of every second factor")
    reset.add_argument("--all", action="store_true", required=True)
    commands.add_parser("la-tariffs", help="DPD audit price lists: load, activate, list")
    commands.add_parser("la-rates", help="DPD audit NBP exchange rates: fetch, load, list")
    commands.add_parser(
        "erply-sample-check", help="compare stock and open orders with Erply, print counts (E06)"
    )
    commands.add_parser("sp-forecast-quality", help="forecast quality report of Supply Planner")
    args = parser.parse_args(arguments)

    configure_logging()
    settings = get_settings()
    try:
        if args.command == "migrate":
            migrate(settings)
            logger.info("cli.migrate_done")
        elif args.command == "create-admin":
            create_admin(settings, args.login, args.name)
        elif args.command == "end-sessions":
            end_sessions(settings)
        elif args.command == "verify-mfa-secrets":
            return verify_mfa_secrets(settings)
        elif args.command == "rotate-totp-key":
            rotate_totp_key(settings)
        elif args.command == "verify-secrets":
            return verify_secrets(settings)
        elif args.command == "rotate-secret-key":
            rotate_secret_key(settings)
        elif args.command == "reset-mfa":
            reset_mfa_all(settings)
    except SystemExit:
        raise
    except Exception as exc:
        logger.error("cli.command_failed", exc_info=exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
