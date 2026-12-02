"""The forecast quality report (WP6 slice 14; SUP-16, D-50, FQ01): the mandatory section
"Limitations", marked cases apart, and the command on the database."""

from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.modules.supply_planner.domain.quality import case
from app.modules.supply_planner.services import quality
from tests.integration.test_supply_planner_run import NOW, factory, world
from tests.unit.test_sp_quality import REF, UNKNOWN, weeks

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]


def test_the_report_has_its_limitations_and_marks() -> None:
    clean = case("SKU-1 / Main", "Maker", weeks([10] * 13, [12] * 26), REF, 13, 8)
    marked = case("SKU-2 / Main", "Maker", weeks([10] * 12 + [0], [12] * 26, UNKNOWN), REF, 13, 8)
    assert clean is not None and marked is not None
    text = quality.report([clean, marked], date(2027, 7, 5), 13)
    assert "## Ограничения" in text and "не восстановлены" in text
    assert "SKU-2 / Main ⚠" in text and "SKU-1 / Main |" in text
    assert "| 4 нед. | все | 2 |" in text


def test_the_command_writes_its_report(
    engine: Engine, factory: sessionmaker[Session], world: dict[str, int], tmp_path: Path
) -> None:
    out = tmp_path / "quality.md"
    printed: list[str] = []
    code = quality.main(["--dates", "2", "--out", str(out)], factory, NOW.date(), printed.append)
    assert code == 0 and printed == [f"Report written: {out}"]
    text = out.read_text(encoding="utf-8")
    # The product first sold in January 2027, after every reference date: no case, still a report.
    assert "Случаев: 0" in text and "## Ограничения" in text
