"""Parity with kts-logistics-auditor on real files (WP3, D-57): runs only on request.

    $env:KTS_LA_PARITY_OLD_REPO = "C:\\Projects\\kts-logistics-auditor"
    python -m pytest tests/modules/logistics_audit/test_parity.py -s

The same workbooks, price lists and exchange rates go through the old program (its own Python,
SQLite, a temporary folder) and through the module (the test database). Both snapshots stay in a
temporary folder that is removed at the end, and the module's tables are emptied afterwards. The
output is counts, table and column names and cell coordinates only: no value of a real file is
shown (tools/la_parity/snapshot.py). Without the variable the test is skipped: the real files are
on the owner's computer only and never in Git or CI.
"""

import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session

from app.core.db import create_session_factory
from app.core.errors import AppError
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import SCHEMA, Base
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.rates import load_rates
from app.modules.logistics_audit.services.report import build_report
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff
from app.modules.logistics_audit.services.workflow import import_upload

TOOLS = Path(__file__).resolve().parents[3] / "tools" / "la_parity"
sys.path.insert(0, str(TOOLS))
import snapshot  # noqa: E402 - tools/la_parity

OLD_REPO = os.environ.get("KTS_LA_PARITY_OLD_REPO")
# Where the old program's workbooks are: the files as they came, then its stored copies.
SOURCES = ("data/raw", "materials", "var/files", "tmp")
TIMEOUT_SECONDS = 3600
TRIAL_NOTE = "TRIAL RUN on other sources: not the acceptance parity (D-57)"

pytestmark = pytest.mark.skipif(
    not OLD_REPO, reason="parity on real files: set KTS_LA_PARITY_OLD_REPO (D-57)"
)


def old_snapshot(
    repo: Path,
    work: Path,
    sources: list[Path],
    tariffs: list[Path],
    rates: list[Path],
    note: str,
) -> Path:
    """Run the old program's side in its own Python; nothing is written into its repository."""
    out = work / "old.json"
    folder = work / "old"
    folder.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("KTS_") and k not in {"PYTHONPATH", "VIRTUAL_ENV", "PYTHONHOME"}
    }
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    command = [
        str(repo / ".venv" / "Scripts" / "python.exe"),
        str(TOOLS / "old_side.py"),
        # The code that runs is the checked repository's (exit code 3 otherwise).
        "--repo",
        str(repo),
        "--work",
        str(folder),
        "--out",
        str(out),
        "--tariffs",
        *map(str, tariffs),
        "--rates",
        *map(str, rates),
        "--source",
        *map(str, sources),
    ]
    # Told by a fixed text only: the stage and the exit code (D-57, review WP3).
    failure = snapshot.run_quietly(command, folder, env, TIMEOUT_SECONDS)
    if failure is not None:
        pytest.fail(note + failure, pytrace=False)
    return out


def old_revision(repo: Path) -> tuple[str, bool]:
    """The old repository's commit and whether its code is as committed (L01 names a6955ac).
    Either is confirmed only by a git command that succeeded: a failed one gives no commit and
    no clean tree, never an empty answer read as "nothing changed" (review WP3, cycle 2)."""
    git = shutil.which("git")
    if git is None:
        return "", False
    head = subprocess.run(
        [git, "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=False
    )
    status = subprocess.run(
        # No optional locks: a plain status refreshes the old repository's index (read only).
        [git, "--no-optional-locks", "-C", str(repo), "status", "--porcelain", "--", "app"],
        capture_output=True,
        text=True,
        check=False,
    )
    commit = head.stdout.strip() if head.returncode == 0 else ""
    clean = status.returncode == 0 and not status.stdout.strip()
    return commit, clean


def test_the_module_matches_the_old_program_on_real_files(
    module_engine: Engine, migrated_engine: Engine
) -> None:
    assert OLD_REPO is not None
    repo = Path(OLD_REPO)
    chosen = os.environ.get("KTS_LA_PARITY_SOURCES")  # other folders, for a trial run
    folders = [Path(x) for x in chosen.split(os.pathsep)] if chosen else [repo / x for x in SOURCES]
    sources = [folder for folder in folders if folder.is_dir()]
    # Other files than D-57's: marked before either side runs, so that no outcome of the run,
    # a failure included, reads as the acceptance (review WP3, cycle 2).
    note = TRIAL_NOTE + "\n" if chosen else ""
    if chosen:
        print("\n" + TRIAL_NOTE)
    tariffs = sorted((repo / "data" / "tariffs").glob("*.csv"))
    rates = sorted((repo / "data" / "rates").glob("*.json"))
    factory = create_session_factory(module_engine)

    @contextmanager
    def session() -> Iterator[Session]:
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
        connect=module_engine.connect,
        session=session,
    )
    names = ", ".join(f'"{SCHEMA}"."{table.name}"' for table in Base.metadata.sorted_tables)
    try:
        with tempfile.TemporaryDirectory(prefix="la-parity-") as folder:
            work = Path(folder)
            old = snapshot.load(old_snapshot(repo, work, sources, tariffs, rates, note))
            settings = Settings(data_dir=work / "new", rates_dir=work / "new" / "rates")
            settings.ensure_directories()
            settings.rates_dir.mkdir(parents=True, exist_ok=True)
            new = snapshot.drive(side, factory, settings, snapshot.collect(sources), tariffs, rates)
            same, lines = snapshot.compare(old, new)
    finally:
        # The real rows do not stay in the test database.
        with migrated_engine.begin() as connection:
            connection.execute(text(f"TRUNCATE {names}, core.audit_log RESTART IDENTITY CASCADE"))
    # Equal is not enough: two empty or two failed runs are equal too (ACCEPTANCE_V1 L01).
    head, clean = old_revision(repo)
    problems = snapshot.acceptance_problems(old, new)
    if not head or not head.startswith(snapshot.ACCEPTANCE_REVISION) or not clean:
        problems.append(
            f"the old program is at {head[:7] or '?'}{'' if clean else ' with changed code'}; "
            f"L01 needs {snapshot.ACCEPTANCE_REVISION} as committed"
        )
    lines[-1:-1] = [snapshot.loaded_counts(old), snapshot.loaded_counts(new)]
    if chosen:
        # Other files than D-57's: only the comparison, never the acceptance, whatever it shows.
        lines.extend(f"trial run: {problem}" for problem in problems)
        lines.append(TRIAL_NOTE)
        problems = []
    else:
        lines.extend(f"NOT ACCEPTANCE: {problem}" for problem in problems)
        if not problems and same:
            lines.append("ACCEPTANCE L01: met")
    print("\n" + "\n".join(lines))
    if not same or problems:
        pytest.fail("\n".join(lines), pytrace=False)
