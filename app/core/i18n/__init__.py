"""Message catalogue (ported from kts-logistics-auditor).

Every human-facing text lives in ``<language>.json`` and is addressed by key; code never holds
display strings. Russian is the reference catalogue. Another catalogue may mark a key as not yet
translated with ``null``; such keys fall back to Russian. Modules add their keys under their own
prefix (``logistics_audit.``, ``supply_planner.``).
"""

import json
import logging
from functools import cache
from pathlib import Path
from typing import Any, Final, get_args

from app.core.config import Language

CATALOG_DIR: Final = Path(__file__).resolve().parent
REFERENCE_LANGUAGE: Final[Language] = "ru"
LANGUAGES: Final[tuple[Language, ...]] = get_args(Language)

logger = logging.getLogger(__name__)


# Module catalogues: key prefix -> directory with ``<language>.json``. Registered by the
# composition root (``app.main``): the core imports no module (D-06).
_MODULE_CATALOGS: dict[str, Path] = {}


def register_catalog(prefix: str, directory: Path) -> None:
    """Add a module's catalogue: its keys are looked up as ``<prefix><key>``."""
    if not prefix.endswith(".") or prefix.startswith("."):
        raise ValueError("a catalogue prefix ends with a dot, like 'logistics_audit.'")
    known = _MODULE_CATALOGS.get(prefix)
    if known is not None and known != directory:
        raise ValueError(f"catalogue prefix {prefix} is already registered")
    _MODULE_CATALOGS[prefix] = directory
    load_catalog.cache_clear()


def _read(path: Path) -> dict[str, str | None]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"catalogue {path.name} must be a JSON object")
    return data


@cache
def load_catalog(language: Language) -> dict[str, str | None]:
    data = _read(CATALOG_DIR / f"{language}.json")
    for prefix, directory in _MODULE_CATALOGS.items():
        for key, value in _read(directory / f"{language}.json").items():
            if prefix + key in data:
                raise ValueError(f"catalogue key {prefix + key} is defined twice")
            data[prefix + key] = value
    return data


def template(key: str, language: Language) -> str:
    """The text as the catalogue holds it, {placeholders} unfilled: for a script that fills them."""
    text = load_catalog(language).get(key)
    if text is None and language != REFERENCE_LANGUAGE:
        text = load_catalog(REFERENCE_LANGUAGE).get(key)
    if text is None:
        logger.warning("i18n.missing_key")
        return key
    return text


def translate(key: str, language: Language, **params: Any) -> str:
    # A placeholder without a value stays visible as {name}. Raising here would turn an error
    # message into a second, unexplained error.
    return template(key, language).format_map(_KeepMissing(params))


class _KeepMissing(dict[str, Any]):
    def __missing__(self, name: str) -> str:
        logger.warning("i18n.missing_param")
        return "{" + name + "}"


def negotiate_language(accept_language: str | None, default: Language) -> Language:
    """The supported language with the highest positive q-weight in an Accept-Language header.

    ``q=0`` means "not acceptable". Equal weights keep the header's order.
    """
    if not accept_language:
        return default
    best: tuple[float, int, Language] | None = None
    for position, part in enumerate(accept_language.split(",")):
        tag, _, rest = part.strip().partition(";")
        primary = tag.strip().lower().split("-", 1)[0]
        weight = 1.0
        for parameter in rest.split(";"):
            name, _, value = parameter.strip().partition("=")
            if name.strip().lower() == "q":
                try:
                    weight = float(value)
                except ValueError:
                    weight = 0.0
        if not 0 < weight <= 1:  # also refuses nan and values above 1
            continue
        for language in LANGUAGES:
            if primary == language and (best is None or (weight, -position) > best[:2]):
                best = (weight, -position, language)
    return best[2] if best else default


def pick_language(cookie: str | None, accept_language: str | None, default: Language) -> Language:
    """The language chosen in the interface (cookie) wins over the browser's preference."""
    for language in LANGUAGES:
        if cookie == language:
            return language
    return negotiate_language(accept_language, default)
