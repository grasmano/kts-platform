"""Database engine, sessions, schemas and migrations (D-01, ARCHITECTURE §3, §5).

One PostgreSQL database, one schema per module. ``pricing`` is reserved for the future module
(D-30) and stays empty in V1.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Final, Literal

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine, MetaData, create_engine, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import Settings

PROJECT_ROOT: Final = Path(__file__).resolve().parent.parent.parent
MIGRATIONS_DIR: Final = PROJECT_ROOT / "migrations"

CORE_SCHEMA: Final = "core"
# Every schema of V1, in creation order. Modules write only to their own (D-06).
SCHEMAS: Final = (CORE_SCHEMA, "erply", "catalog", "logistics_audit", "supply_planner", "pricing")

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


Role = Literal["web", "worker", "migrate"]


def create_db_engine(settings: Settings, role: Role = "web") -> Engine:
    """Engine with server-side limits for the role (SECURITY_BASELINE §9)."""
    statement_timeout = {
        "web": settings.web_statement_timeout_ms,
        "worker": settings.worker_statement_timeout_ms,
        "migrate": 0,
    }[role]
    options = (
        f"-c statement_timeout={statement_timeout} "
        f"-c idle_in_transaction_session_timeout={settings.idle_in_transaction_timeout_ms} "
        "-c timezone=UTC"
    )
    # The application acts as the restricted role kts_app: no DDL, journal append-only
    # (SECURITY_BASELINE §9). Migrations keep the owner role. The name is validated in Settings.
    if role != "migrate" and settings.db_app_role:
        options += f" -c role={settings.db_app_role}"
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        connect_args={"options": options, "application_name": f"kts-{role}"},
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def database_is_ready(engine: Engine) -> bool:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception:
        return False
    return True


def alembic_config(engine: Engine) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    # The engine carries the URL, so the secret never goes into the Alembic config.
    config.attributes["engine"] = engine
    config.attributes["configure_logger"] = False
    return config


def upgrade_database(engine: Engine, revision: str = "head") -> None:
    command.upgrade(alembic_config(engine), revision)


def downgrade_database(engine: Engine, revision: str = "base") -> None:
    command.downgrade(alembic_config(engine), revision)
