"""The old program's side of the parity run: run with kts-logistics-auditor's own Python.

    <old repo>/.venv/Scripts/python.exe tools/la_parity/old_side.py \
        --work <empty folder> --out <snapshot.json> --tariffs <csv>... --rates <json>... \
        --source <folder>...

Everything it writes goes to ``--work``: the SQLite database, the stored copies and the rate
evidence. The old repository is only read (AGENTS.md): no settings file of it is loaded (the
working folder is the current one), and no bytecode is written next to its code.
"""

import argparse
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

sys.dont_write_bytecode = True

import snapshot  # noqa: E402 - this script's own folder
from app.config import Settings  # noqa: E402 - the old program
from app.db import Base, create_db_engine, create_session_factory, upgrade_database  # noqa: E402
from app.errors import AppError  # noqa: E402
from app.services.analysis import run_analysis  # noqa: E402
from app.services.rates import load_rates  # noqa: E402
from app.services.report import build_report  # noqa: E402
from app.services.tariffs import activate_tariff, load_tariff  # noqa: E402
from app.services.workflow import import_upload  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tariffs", type=Path, nargs="*", default=[])
    parser.add_argument("--rates", type=Path, nargs="*", default=[])
    parser.add_argument("--source", type=Path, nargs="+", required=True)
    args = parser.parse_args()

    settings = Settings(data_dir=args.work / "var", rates_dir=args.work / "rates")
    settings.ensure_directories()
    settings.rates_dir.mkdir(parents=True, exist_ok=True)
    upgrade_database(settings)
    engine = create_db_engine(settings)
    factory = create_session_factory(engine)

    @contextmanager
    def session() -> Iterator[object]:
        with factory() as opened:
            yield opened

    side = snapshot.Side(
        import_upload=import_upload,
        load_tariff=load_tariff,
        activate_tariff=activate_tariff,
        load_rates=load_rates,
        run_analysis=run_analysis,
        build_report=build_report,
        app_error=AppError,
        metadata=Base.metadata,
        connect=engine.connect,
        session=session,
    )
    try:
        result = snapshot.drive(
            side, factory, settings, snapshot.collect(args.source), args.tariffs, args.rates
        )
    finally:
        engine.dispose()
    snapshot.dump(result, args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
