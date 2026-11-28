"""Settings of the module (ported from kts-logistics-auditor ``app/config.py``).

Installation values come from ``KTS_LA_``-prefixed environment variables, as the platform's own
settings come from ``KTS_`` ones; the project ``.env`` is not read. What the services receive is
a frozen ``Settings``: the installation values plus the person acting (``actor``), which the
web layer sets per request (audit R5: the author is the platform user, not ``local-operator``).

Gone with the desktop: host, port and launcher timeout (the platform serves the module), the
database URL (the platform's engine) and the backup folder (the platform backs up, WP8). The
tolerance seeds are gone too: the baseline migration seeds the old defaults, and the settings
screen changes them (R081-R083, R100).
"""

from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Final

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.audit.journal import SYSTEM_ACTOR, Actor
from app.core.config import Language
from app.core.db import PROJECT_ROOT

__all__ = ["Language", "Settings", "get_settings"]

# Development default; on the server KTS_LA_DATA_DIR points at the module's volume (WP8).
DEFAULT_DATA_DIR: Final = PROJECT_ROOT / "var" / "logistics_audit"
UNSET_DIR: Final = Path()


class Environment(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KTS_LA_", env_file=None, extra="ignore")

    data_dir: Path = DEFAULT_DATA_DIR
    # Saved NBP answers the exchange rates were loaded from.
    rates_dir: Path | None = None
    default_language: Language = "ru"
    max_upload_bytes: int = Field(default=20 * 1024 * 1024, gt=0)
    max_sheets: int = Field(default=20, gt=0)
    max_rows: int = Field(default=200_000, gt=0)
    implausible_density_kg_per_dm3: Decimal = Field(default=Decimal("1"), gt=0)
    order_match_window_days: int = Field(default=30, ge=0)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = DEFAULT_DATA_DIR
    # Saved NBP answers; empty: ``<data_dir>/rates``.
    rates_dir: Path = UNSET_DIR
    default_language: Language = "ru"

    # Limits for an incoming workbook, checked before it is parsed (R031, R033). The XLSX
    # container itself (unpacked size, entries, parts) is checked by the platform with its own
    # limits (``app.core.files``): the module's old unpacked-size and entry settings are gone.
    max_upload_bytes: int = 20 * 1024 * 1024
    max_sheets: int = 20
    max_rows: int = 200_000

    # A product heavier than this per cubic decimetre of its stated box is flagged as having
    # implausible dimensions (R016). A data-quality warning, not a business rule.
    implausible_density_kg_per_dm3: Decimal = Decimal("1")

    # An order links to a shipment only if its file's day is at most this many days from the
    # shipment's sending date (R056; owner of the old project, 24.09.2026: 30).
    order_match_window_days: int = 30

    # Who acts: written to the platform journal and to a saved analysis (audit R5).
    actor: Actor = field(default=SYSTEM_ACTOR, compare=False)

    def __post_init__(self) -> None:
        if self.rates_dir == UNSET_DIR:
            object.__setattr__(self, "rates_dir", self.data_dir / "rates")

    @property
    def files_dir(self) -> Path:
        """Accepted source files, stored under content-derived names (R034)."""
        return self.data_dir / "files"

    def acting(self, actor: Actor) -> "Settings":
        return replace(self, actor=actor)

    def ensure_directories(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.files_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    env = Environment()
    values = env.model_dump()
    values["rates_dir"] = values["rates_dir"] or UNSET_DIR
    return Settings(**values)
