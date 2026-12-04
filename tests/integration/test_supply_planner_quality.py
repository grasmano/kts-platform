"""The forecast quality report (WP6 slice 14; SUP-16, D-50, FQ01): the mandatory section
"Limitations", marked cases apart, and the command on the database."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog import service as catalog_service
from app.catalog.models import Warehouse
from app.modules.supply_planner.domain.quality import case
from app.modules.supply_planner.services import quality, reference
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, world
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


def test_missing_setup_and_built_cases_do_not_contradict() -> None:
    """Review of Gate 5: with cases built, the report does not say there will be none."""
    clean = case("SKU-1 / Main", "Maker", weeks([10] * 13, [12] * 26), REF, 13, 8)
    assert clean is not None
    with_case = quality.report([clean], date(2027, 7, 5), 13, ["gap_demand"])
    assert "случаи неполные" in with_case and "случаев не будет" not in with_case
    without = quality.report([], date(2027, 7, 5), 13, ["gap_demand"])
    assert "случаев не будет" in without


def test_the_under_forecast_is_in_whole_pieces() -> None:
    """FQ01: Σ (A - F) of mean-based forecasts printed with 25 decimals; pieces are whole."""
    assert quality._units(Decimal("600.9865698997410712570225820")) == Decimal(601)
    assert quality._units(Decimal("2.5")) == Decimal(3)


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
    assert "Настройка модуля не завершена" not in text  # the world is set up


def test_an_empty_report_names_the_missing_setup(
    engine: Engine, factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """FQ01: on a base without the module's setup the report says why it has no case."""
    out = tmp_path / "quality.md"
    assert quality.main(["--out", str(out)], factory, NOW.date(), lambda _: None) == 0
    text = out.read_text(encoding="utf-8")
    assert "Случаев: 0" in text
    assert (
        "**Настройка модуля не завершена, случаев не будет:** нет производителя с отметкой "
        "«в модуле»; нет склада с ролью «Склад планирования»; нет типа документа с классом "
        "«спрос»." in text
    )


def test_a_manufacturer_without_products_is_named(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    with Session(engine) as db:
        db.add(Warehouse(source_system="erply", external_id=1, name="Main"))
        db.flush()
        main = db.scalars(select(Warehouse.id)).one()
        catalog_service.set_warehouse_role(db, ACTOR, main, "planning", MANUAL, "plan")
        catalog_service.set_document_class(db, ACTOR, "INVWAYBILL", "demand", MANUAL, "x")
        reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (99,), ()), MANUAL, "x"
        )
        db.commit()
    with factory() as db:
        assert quality.setup_gaps(db) == ["gap_products"]
