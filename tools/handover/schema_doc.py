"""The table list of the data schema, generated from the SQLAlchemy models (WP9, handover).

``docs/DATA_SCHEMA_TABLES.md`` is written by this script and never by hand: every column with its
type, NULL, primary key, unique and foreign key. The overview with the meaning of each table is
``docs/DATA_SCHEMA.md``. The test ``tests/unit/test_handover.py`` fails when the file lags behind
the models, so a new migration comes with a regenerated file.

    python tools/handover/schema_doc.py            # write the file
    python tools/handover/schema_doc.py --check    # exit 1 if the file is out of date
"""

import argparse
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path

from sqlalchemy import Column, Table, UniqueConstraint
from sqlalchemy.dialects import postgresql

ROOT = Path(__file__).resolve().parents[2]
OUTPUT = ROOT / "docs" / "DATA_SCHEMA_TABLES.md"
SCHEMA_ORDER = ("core", "catalog", "erply", "supply_planner", "logistics_audit")

HEADER = """\
# Схема данных — таблицы и колонки

Файл создан скриптом `tools/handover/schema_doc.py` из моделей SQLAlchemy. Вручную не правится:
после изменения моделей запустите скрипт. Тест не даст закоммитить устаревший файл. Смысл таблиц,
роли БД и правила хранения — `docs/DATA_SCHEMA.md`.

Обозначения в колонке «Ключ»: **PK** — первичный ключ, **U** — входит в уникальное ограничение
(номер ограничения в таблице), **→ схема.таблица.колонка** — внешний ключ.
"""


def all_tables() -> list[Table]:
    """Every table of the platform: the shared metadata and the one of module L."""
    import app.catalog.models
    import app.core.audit.models
    import app.core.auth.models
    import app.core.credentials.models
    import app.core.jobs.models
    import app.integrations.erply.models
    import app.modules.logistics_audit.models
    import app.modules.supply_planner.models  # noqa: F401
    from app.core.db import Base
    from app.modules.logistics_audit.db import Base as LogisticsAuditBase

    tables = [*Base.metadata.tables.values(), *LogisticsAuditBase.metadata.tables.values()]
    return sorted(tables, key=lambda t: (_schema_rank(t.schema), t.name))


def _schema_rank(schema: str | None) -> int:
    return SCHEMA_ORDER.index(schema) if schema in SCHEMA_ORDER else len(SCHEMA_ORDER)


def _unique_groups(table: Table) -> dict[str, list[int]]:
    """Column name -> the numbers of the unique constraints and unique indexes it is in.

    A partial unique index (``WHERE …``) counts too: it is the rule "one active row" of the
    versioned tables.
    """
    sets: set[tuple[str, ...]] = set()
    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint):
            sets.add(tuple(c.name for c in constraint.columns))
    for index in table.indexes:
        if index.unique:
            sets.add(tuple(c.name for c in index.columns))
    for column in table.columns:
        if column.unique:
            sets.add((column.name,))
    groups: dict[str, list[int]] = {}
    for number, names in enumerate(sorted(s for s in sets if s), start=1):
        for name in names:
            groups.setdefault(name, []).append(number)
    return groups


def _key(column: Column[object], unique: dict[str, list[int]]) -> str:
    parts: list[str] = []
    if column.primary_key:
        parts.append("PK")
    if column.name in unique:
        parts.append("U" + ",".join(str(n) for n in unique[column.name]))
    for fk in sorted(column.foreign_keys, key=lambda f: f.target_fullname):
        target = fk.column
        parts.append(f"→ {target.table.fullname}.{target.name}")
    return " ".join(parts)


def _type(column: Column[object]) -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]  # SQLAlchemy's stub
    return str(column.type.compile(dialect=dialect)).replace("|", "/")


def render(tables: Iterable[Table]) -> str:
    lines = [HEADER]
    schema: str | None = None
    for table in tables:
        if table.schema != schema:
            schema = table.schema
            lines += [f"## Схема `{schema}`", ""]
        unique = _unique_groups(table)
        lines += [
            f"### `{table.fullname}`",
            "",
            "| Колонка | Тип | NULL | Ключ |",
            "|---|---|---|---|",
        ]
        for column in table.columns:
            null = "да" if column.nullable else "нет"
            lines.append(f"| `{column.name}` | {_type(column)} | {null} | {_key(column, unique)} |")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="schema_doc.py", description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="exit 1 if the file is out of date")
    args = parser.parse_args(argv)
    text = render(all_tables())
    current = OUTPUT.read_text(encoding="utf-8") if OUTPUT.exists() else ""
    if args.check:
        if current != text:
            print(f"{OUTPUT.relative_to(ROOT)} is out of date: run tools/handover/schema_doc.py")
            return 1
        print(f"{OUTPUT.relative_to(ROOT)} is up to date")
        return 0
    if current != text:
        OUTPUT.write_text(text, encoding="utf-8", newline="\n")
        print(f"written: {OUTPUT.relative_to(ROOT)}")
    else:
        print(f"unchanged: {OUTPUT.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    sys.exit(main())
