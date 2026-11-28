"""The card explains how our weight was reached, step by step, and marks what is wrong (R114, R118).

Worked out by hand, fictional throughout (R104). International divisor 5000, domestic 6000 with
volumetric weight counted only above 10 kg (R058, R103); a weight discrepancy needs more than
1 kg and more than 10 % (R100); the technical limit is 31.50 kg a parcel, strictly above (R061).

- S1, international: the order's box 60 x 40 x 30 cm, gross 14 kg. 72 000 / 5000 = 14.40 kg
  volumetric, the larger of the two, so 14.40 kg is our weight. DPD weighs 44.52 kg: +30.12 kg,
  30.12 / 14.40 = +209.2 % — a discrepancy. DPD's weight is over 31.50, ours is not, and the
  limit is charged: doubtful. An unknown line "Fictional mystery fee" is on the invoice too.
- S2, domestic: the order has no gross weight, so the product master's box counts: 20 x 25 x 50
  cm, 4 kg. 25 000 / 6000 = 4.1666… = 4.17 kg, over the gross but not over 10 kg, so our weight
  is the gross 4.00 kg. DPD weighs 6.01 kg: +2.01 kg, 2.01 / 4 = +50.25 % = +50.3 % — a
  discrepancy. No limit on domestic parcels: the conclusion is on the weight.
- S3: no article on the invoice — nothing to reckon with, no steps.
- S5, international: the order has a box of 10 x 10 x 10 cm but no gross weight, so the master's
  box counts: 80 x 60 x 50 cm, 28 kg. 240 000 / 5000 = 48.00 kg. DPD weighs 48 kg: +0.00 kg,
  +0.0 %. Both weights are over 31.50: the charge is founded.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.i18n import load_catalog
from app.modules.logistics_audit.models import Shipment
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_company_orders, import_dpd_invoice
from app.modules.logistics_audit.services.weight_steps import STEP_KEYS
from tests.modules.logistics_audit.builders import (
    detail,
    header,
    order,
    product,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

S1, S2, S3, S5 = "4100000000001", "4100000000002", "4100000000003", "4100000000005"
LIMIT = "Exceeding the technical limitations"
MYSTERY = "Fictional mystery fee"


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


def invoice_rows() -> list[dict[str, Any]]:
    return [
        header(S1, "Forwarding services", 45.10, 45.10 + 18.20 + 3.00, weight=44.52,
               remarks1="REF-1;SKU-A;Fictional boiler;;;;"),
        detail(S1, f"{LIMIT}||{S1}", 18.20),
        detail(S1, f"{MYSTERY}||{S1}", 3.00),
        header(S2, "Domestic services", 20.00, 20.00, weight=6.01, destination="WA2",
               remarks1="REF-2;SKU-S;Fictional lamp;;;;"),
        header(S3, "Forwarding services", 30.00, 30.00, weight=20, remarks1=";;x;;;;"),
        header(S5, "Forwarding services", 45.10, 45.10 + 20.00, weight=48,
               remarks1="REF-5;SKU-B;Fictional boiler XL;;;;"),
        detail(S5, f"{LIMIT}||{S5}", 20.00),
    ]  # fmt: skip


@pytest.fixture
def run_id(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    book = write_order_book(
        tmp_path / "orders.xlsx",
        [
            order("REF-1", "SKU-A", weight=14, size=(60, 40, 30)),
            order("REF-2", "SKU-S", country="PL", weight=None, size=(20, 25, 50)),
            order("REF-5", "SKU-B", weight=None, size=(10, 10, 10)),
        ],
        [
            product("SKU-A", 60, 40, 30, 14),
            product("SKU-S", 20, 25, 50, 4),
            product("SKU-B", 80, 60, 50, 28),
        ],
    )
    import_company_orders(factory, settings, book, "All orders 19.08.2026.xlsx")
    path = write_workbook(tmp_path / "invoice.xlsx", invoice_rows())
    import_dpd_invoice(factory, settings, path, path.name)
    return run_analysis(factory, settings)


def card(client: TestClient, factory: sessionmaker[Session], run_id: int, consignment: str) -> Any:
    with factory() as session:
        shipment_id = session.scalar(
            select(Shipment.id).where(Shipment.consignment_no == consignment)
        )
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/shipments/{shipment_id}")
    assert response.status_code == 200
    return response.json()


def step(key: str, problem: bool = False, **params: Any) -> dict[str, Any]:
    return {"key": key, "params": params, "problem": problem}


def test_r114_a_doubtful_charge_is_reckoned_step_by_step(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    box: dict[str, Any] = {"length": "60", "width": "40", "height": "30"}
    assert card(client, factory, run_id, S1)["weight_steps"] == [
        step("box_order", **box),
        step("volumetric", **box, divisor=5000, volumetric="14.40"),
        step("gross", gross="14.00"),
        step("expected", expected="14.40"),
        step("dpd_discrepancy", True, actual="44.52", difference="+30.12", percent="+209.2"),
        step("limit_dpd_over", limit="31.50", actual="44.52"),
        step("limit_ours_under", True, limit="31.50", expected="14.40"),
        step("conclusion_doubtful", True),
    ]


def test_r114_below_the_floor_our_weight_is_the_gross_from_the_master(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    box: dict[str, Any] = {"length": "20", "width": "25", "height": "50"}
    assert card(client, factory, run_id, S2)["weight_steps"] == [
        step("box_product", **box),
        step("volumetric", **box, divisor=6000, volumetric="4.17"),
        step("gross", gross="4.00"),
        step("expected_below_floor", expected="4.00", floor="10.00"),
        step("dpd_discrepancy", True, actual="6.01", difference="+2.01", percent="+50.3"),
        step("conclusion_weight_discrepancy", True),
    ]


def test_r114_a_founded_charge_is_marked_nowhere(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    box: dict[str, Any] = {"length": "80", "width": "60", "height": "50"}
    assert card(client, factory, run_id, S5)["weight_steps"] == [
        step("box_product", **box),
        step("volumetric", **box, divisor=5000, volumetric="48.00"),
        step("gross", gross="28.00"),
        step("expected", expected="48.00"),
        step("dpd_ok", actual="48.00", difference="+0.00", percent="+0.0"),
        step("limit_dpd_over", limit="31.50", actual="48.00"),
        step("limit_ours_over", limit="31.50", expected="48.00"),
        step("conclusion_founded"),
    ]


def test_r114_without_our_weight_there_are_no_steps(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    assert card(client, factory, run_id, S3)["weight_steps"] is None


def test_r118_problem_verdicts_and_their_lines_are_marked(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    """Weight discrepancy and the unknown line are problems; the limit charge agrees with DPD's
    own weight and has no price list here, so neither it nor its line is one."""
    body = card(client, factory, run_id, S1)
    marked = {verdict["rule"]: verdict["problem"] for verdict in body["verdicts"]}
    assert (marked["weight"], marked["technical_limit"], marked["other_charge"]) == (
        True,
        False,
        True,
    )
    assert [(line["charge_type"], line["problem"]) for line in body["charge_lines"]] == [
        ("Forwarding services", False),
        (LIMIT, False),
        (MYSTERY, True),
    ]


def test_r112_the_limit_tab_shows_the_box_our_weight_was_reckoned_on(
    client: TestClient, run_id: int
) -> None:
    """S5's order has a box but no gross: the weight is reckoned on the master's box, and the
    tab must name that one, not the order's."""
    rows = client.get(f"/api/logistics-audit/analyses/{run_id}/technical-limit").json()["rows"]
    [founded] = [row for row in rows if row["consignment_no"] == S5]
    assert founded["dimensions"] == ["80", "60", "50"]


@pytest.mark.parametrize("key", sorted(STEP_KEYS))
def test_r047_every_step_has_a_text_in_both_languages(key: str) -> None:
    """A safeguard, green from the start: a step without a text would show its key."""
    texts = [load_catalog(language).get(f"ui.steps.{key}") for language in ("ru", "en")]
    assert all(texts) and texts[0] != texts[1], key
