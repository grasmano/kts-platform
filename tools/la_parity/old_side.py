"""The old program's side of the parity run: run with kts-logistics-auditor's own Python.

    <old repo>/.venv/Scripts/python.exe tools/la_parity/old_side.py --repo <old repo> \
        --work <empty folder> --out <snapshot.json> --tariffs <csv>... --rates <json>... \
        --source <folder>...

The old program's code is imported from ``--repo`` and nowhere else: the revision the test
checks is the code that runs (L01, review WP3). An installed copy elsewhere in the environment
stops the run with exit code 3.

Everything it writes goes to ``--work``: the SQLite database, the stored copies and the rate
evidence. The old repository is only read (AGENTS.md): no settings file of it is loaded (the
working folder is the current one), and no bytecode is written next to its code.
"""

import argparse
import importlib
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

sys.dont_write_bytecode = True

import snapshot  # noqa: E402 - this script's own folder, before the old repository's path

WRONG_CODE_EXIT = 3


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--tariffs", type=Path, nargs="*", default=[])
    parser.add_argument("--rates", type=Path, nargs="*", default=[])
    parser.add_argument("--source", type=Path, nargs="+", required=True)
    args = parser.parse_args()

    repo = args.repo.resolve()
    sys.path.insert(0, str(repo))
    app = importlib.import_module("app")
    if not Path(app.__file__ or "").resolve().is_relative_to(repo):
        return WRONG_CODE_EXIT
    old: dict[str, Any] = {
        name: importlib.import_module(f"app.{name}")
        for name in (
            "config",
            "db",
            "errors",
            "services.analysis",
            "services.rates",
            "services.report",
            "services.tariffs",
            "services.workflow",
        )
    }
    if any(not Path(module.__file__).resolve().is_relative_to(repo) for module in old.values()):
        return WRONG_CODE_EXIT
    db = old["db"]

    settings = old["config"].Settings(data_dir=args.work / "var", rates_dir=args.work / "rates")
    settings.ensure_directories()
    settings.rates_dir.mkdir(parents=True, exist_ok=True)
    db.upgrade_database(settings)
    engine = db.create_db_engine(settings)
    factory = db.create_session_factory(engine)

    @contextmanager
    def session() -> Iterator[object]:
        with factory() as opened:
            yield opened

    side = snapshot.Side(
        import_upload=old["services.workflow"].import_upload,
        load_tariff=old["services.tariffs"].load_tariff,
        activate_tariff=old["services.tariffs"].activate_tariff,
        load_rates=old["services.rates"].load_rates,
        run_analysis=old["services.analysis"].run_analysis,
        build_report=old["services.report"].build_report,
        app_error=old["errors"].AppError,
        metadata=db.Base.metadata,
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
