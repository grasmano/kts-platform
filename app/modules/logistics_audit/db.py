"""The module's tables live in its own schema ``logistics_audit`` (D-01, D-06).

A declarative base of its own, whose metadata carries the schema: the models keep their
unqualified names and foreign keys (``"import_file.id"``), as in kts-logistics-auditor, and still
resolve inside the module's schema. Sessions, engines and migrations are the platform's.
"""

from typing import Final

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

from app.core.db import NAMING_CONVENTION, session_scope

SCHEMA: Final = "logistics_audit"

# Searching a reference or an article in any case, Cyrillic included (R109): PostgreSQL's
# lower() in a UTF-8 database folds every letter (SQLite needed its own py_casefold).
FOLD_FUNCTION: Final = "lower"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA, naming_convention=NAMING_CONVENTION)


__all__ = ["FOLD_FUNCTION", "SCHEMA", "Base", "session_scope"]
