"""Command-line entry for NBP exchange rates; ``scripts/rates.py`` calls ``main``.

A thin shell over the rates service: fetch a period from the NBP website, load a saved answer,
list what is loaded (R074i). The analysis itself never goes online.
"""

import argparse
from collections.abc import Callable
from datetime import date
from pathlib import Path

from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.core.config import get_settings as platform_settings
from app.core.db import create_db_engine, create_session_factory
from app.core.errors import describe
from app.core.logging import configure_logging
from app.modules.logistics_audit.config import Language, Settings, get_settings
from app.modules.logistics_audit.errors import AppError
from app.modules.logistics_audit.i18n import translate
from app.modules.logistics_audit.services.rates import (
    RatesLoadResult,
    fetch_rates,
    list_rate_files,
    load_rates,
)

# International prices are in EUR (D29); the only currency the first version converts.
CURRENCY = "EUR"


# Who acts in the platform journal: an administrator at the server's command line.
CLI_ACTOR = Actor(user_id=None, login="cli:rates")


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
    parser = argparse.ArgumentParser(description=translate("cli.rates.description", language))
    commands = parser.add_subparsers(dest="command", required=True)
    fetch = commands.add_parser("fetch", help=translate("cli.rates.help.fetch", language))
    fetch.add_argument(
        "start", type=date.fromisoformat, help=translate("cli.rates.help.start", language)
    )
    fetch.add_argument(
        "end", type=date.fromisoformat, help=translate("cli.rates.help.end", language)
    )
    load = commands.add_parser("load", help=translate("cli.rates.help.load", language))
    load.add_argument("file", type=Path, help=translate("cli.rates.help.file", language))
    commands.add_parser("list", help=translate("cli.rates.help.list", language))
    args = parser.parse_args(argv)

    settings = settings.acting(CLI_ACTOR)
    settings.ensure_directories()
    if configure_logs:
        configure_logging()
    factory, close = open_factory()
    try:
        if args.command == "fetch":
            saved, result = fetch_rates(factory, settings, CURRENCY, args.start, args.end)
            print(translate("cli.rates.saved", language, path=str(saved)))
            print(_loaded(result, saved.name, language))
        elif args.command == "load":
            print(_loaded(load_rates(factory, settings, args.file), args.file.name, language))
        else:
            summaries = list_rate_files(factory)
            if not summaries:
                print(translate("cli.rates.none", language))
            for item in summaries:
                print(
                    translate(
                        "cli.rates.row",
                        language,
                        file=item.file_id,
                        currency=item.currency,
                        first=item.first_day.isoformat(),
                        last=item.last_day.isoformat(),
                        name=item.source_name,
                    )
                )
        return 0
    except AppError as error:
        view = describe(error.code, language, **error.params)
        print(f"{view.message} {view.hint}")
        return 1
    finally:
        close()


def _loaded(result: RatesLoadResult, name: str, language: Language) -> str:
    key = "cli.rates.already_loaded" if result.duplicate else "cli.rates.loaded"
    return translate(
        key,
        language,
        currency=result.currency,
        name=name,
        first=result.first_day.isoformat(),
        last=result.last_day.isoformat(),
        days=result.days,
        added=result.added,
    )
