"""Application settings (ARCHITECTURE §2, SECURITY_BASELINE §6).

Values come only from ``KTS_``-prefixed environment variables. In production Compose loads them
from ``/etc/kts/platform.env`` (root, 0600); in development from the Compose file. The project
``.env`` is deliberately **not** read: it belongs to the discovery utility and holds Erply
credentials the application does not need.

Secrets are ``SecretStr``: their ``repr`` and serialisation are masked.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

Language = Literal["ru", "en"]
Environment = Literal["dev", "test", "prod"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KTS_", env_file=None, extra="ignore")

    environment: Environment = "dev"
    # SQLAlchemy URL, for example postgresql+psycopg://user:password@host:5432/db. A secret: it
    # carries the password.
    database_url: SecretStr

    default_language: Language = "ru"

    # Seconds the worker sleeps when the queue is empty.
    worker_poll_seconds: float = Field(default=5.0, gt=0, le=300)

    # Server-side limits per role (SECURITY_BASELINE §9).
    web_statement_timeout_ms: int = Field(default=30_000, gt=0)
    worker_statement_timeout_ms: int = Field(default=600_000, gt=0)
    idle_in_transaction_timeout_ms: int = Field(default=60_000, gt=0)
    db_pool_size: int = Field(default=5, ge=1, le=50)
    # The database role the application acts as (``SET ROLE`` at connect, SECURITY_BASELINE §9).
    # Empty: the login role itself. Migrations always run as the login (owner) role.
    db_app_role: str = Field(default="kts_app", pattern=r"^[a-z_][a-z0-9_]{0,62}$|^$")

    # Encryption keys for TOTP secrets: "<key_id>:<Fernet key>" separated by commas, the first
    # is current, the rest only decrypt (rotation, SECURITY_BASELINE §6, §6.1). A secret.
    totp_keys: SecretStr | None = None
    # Encryption keys for integration credentials (D-64), same format, a key of its own, never
    # the TOTP key. Without it the application runs, but credentials cannot be saved or used.
    secret_keys: SecretStr | None = None

    # The site's own origin, for the CSRF Origin/Referer check (SECURITY_BASELINE §7).
    public_origin: str = Field(default="http://127.0.0.1:8800", max_length=200)
    # Session cookies are always Secure (__Host- prefix); browsers accept that on 127.0.0.1.
    session_idle_minutes: int = Field(default=30, ge=5, le=120)
    session_absolute_hours: int = Field(default=12, ge=1, le=24)


@lru_cache
def get_settings() -> Settings:
    # database_url has no default: it must come from the environment.
    return Settings()
