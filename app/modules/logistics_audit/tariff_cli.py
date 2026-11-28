"""Command-line entry for price-list versions; ``scripts/tariffs.py`` calls ``main``.

A thin shell over the tariff service: load a CSV as a draft, put a draft into force, list the
versions. Updating price lists from the interface is out of scope for the first version (R071).
"""

import argparse
from collections.abc import Callable
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.core.config import get_settings as platform_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import describe
from app.core.logging import configure_logging
from app.modules.logistics_audit.config import Settings, get_settings
from app.modules.logistics_audit.errors import AppError
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.services.tariffs import activate_tariff, list_tariffs, load_tariff

# Who acts in the platform journal: an administrator at the server's command line.
CLI_ACTOR = Actor(user_id=None, login="cli:tariffs")


def open_factory() -> tuple[sessionmaker[Session], Callable[[], None]]:
    """Sessions on the platform database, as the worker connects (migrations are separate:
    ``python -m app.cli migrate``)."""
    engine = create_db_engine(platform_settings(), "worker")
    return create_session_factory(engine), engine.dispose


def main(
    argv: list[str] | None = None,
    *,
    settings: Settings | None = None,
    configure_logs: bool = True,
) -> int:
    settings = settings or get_settings()
    language = settings.default_language
    parser = argparse.ArgumentParser(description=translate("cli.tariff.description", language))
    commands = parser.add_subparsers(dest="command", required=True)
    load = commands.add_parser("load", help=translate("cli.tariff.help.load", language))
    load.add_argument("file", type=Path, help=translate("cli.tariff.help.file", language))
    activate = commands.add_parser("activate", help=translate("cli.tariff.help.activate", language))
    activate.add_argument("version", type=int, help=translate("cli.tariff.help.version", language))
    commands.add_parser("list", help=translate("cli.tariff.help.list", language))
    args = parser.parse_args(argv)

    settings = settings.acting(CLI_ACTOR)
    settings.ensure_directories()
    if configure_logs:
        configure_logging()
    factory, close = open_factory()
    try:
        if args.command == "load":
            result = load_tariff(factory, settings, args.file)
            key = "cli.tariff.already_loaded" if result.duplicate else "cli.tariff.loaded"
            print(
                translate(
                    key, language, version=result.version_id, label=result.label, rules=result.rules
                )
            )
        elif args.command == "activate":
            version = activate_tariff(factory, settings, args.version)
            print(
                translate(
                    "cli.tariff.activated",
                    language,
                    version=version.id,
                    label=version.label,
                    day=version.valid_from.isoformat(),
                )
            )
        else:
            summaries = list_tariffs(factory)
            if not summaries:
                print(translate("cli.tariff.none", language))
            for item in summaries:
                print(
                    translate(
                        "cli.tariff.row",
                        language,
                        version=item.version_id,
                        label=item.label,
                        kind=translate(f"tariff.kind.{item.service_kind}", language),
                        day=item.valid_from.isoformat(),
                        status=translate(f"tariff.status.{item.status}", language),
                        rules=item.rules,
                    )
                )
        return 0
    except AppError as error:
        view = describe(error.code, language, **error.params)
        print(f"{view.message} {view.hint}")
        return 1
    finally:
        close()
