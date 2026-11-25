"""Administrative commands. Run: ``python -m app.cli <command>``.

WP1: ``migrate``. WP2 adds the first administrator, ending all sessions and the MFA commands.
A failing command exits with code 1 and logs the failure through ``SafeFormatter``: the driver's
or Alembic's exception text, which may carry a host or a URL, is never printed.
"""

import argparse
import logging
import sys

from app.core.config import get_settings
from app.core.db import create_db_engine, upgrade_database
from app.core.logging import configure_logging

logger = logging.getLogger(__name__)


def migrate() -> None:
    engine = create_db_engine(get_settings(), "migrate")
    try:
        upgrade_database(engine)
    finally:
        engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("migrate", help="apply database migrations up to head")
    args = parser.parse_args(argv)

    configure_logging()
    try:
        if args.command == "migrate":
            migrate()
            logger.info("cli.migrate_done")
    except Exception as exc:
        logger.error("cli.command_failed", exc_info=exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
