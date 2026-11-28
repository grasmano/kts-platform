"""Message catalogue of the module (ported from kts-logistics-auditor, R047, R048).

The texts are the old application's, in ``ru.json`` and ``en.json`` next to this file. They are
part of the platform catalogue under the prefix ``logistics_audit.`` (registered by the
composition root, ``register``); the module looks its keys up without the prefix, as before.

Removed with the desktop shell: the platform's own codes E1000-E1004, the application title,
the backend indicator and the language and theme switches (the platform shell has them).
"""

import json
from functools import cache
from pathlib import Path
from typing import Any, Final

from app.core import i18n as core_i18n
from app.modules.logistics_audit.config import Language

CATALOG_DIR: Final = Path(__file__).resolve().parent
PREFIX: Final = "logistics_audit."


def register() -> None:
    core_i18n.register_catalog(PREFIX, CATALOG_DIR)


@cache
def load_own_catalog(language: Language) -> dict[str, str | None]:
    """The module's keys without the prefix, read from its own files."""
    data = json.loads((CATALOG_DIR / f"{language}.json").read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"catalogue {language}.json must be a JSON object")
    return data


def template(key: str, language: Language) -> str:
    return core_i18n.template(PREFIX + key, language)


def translate(key: str, language: Language, **params: Any) -> str:
    return core_i18n.translate(PREFIX + key, language, **params)


# The old name, for code and tests that read the module's own keys.
load_catalog = load_own_catalog
