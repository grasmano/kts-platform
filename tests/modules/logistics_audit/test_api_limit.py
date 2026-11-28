"""The "Technical limit" tab: is each charge for exceeding the technical limit well founded (R112)?

The customer's main question (owner, 29.09.2026). A charge is doubtful when the customer's own
weight of the parcel does not cross the 31.5 kg limit the charge is for (R006, D27). Worked out by
hand, fictional throughout (R104); the international divisor is 5000 (R058):

- T1: DPD weighs 44.52 kg and charges 18.20. The order's box is 60 x 40 x 30 cm, 14 kg gross:
  72 000 / 5000 = 14.40 kg volumetric, so 14.40 kg expected — below 31.5: doubtful.
- T2: DPD weighs 48 kg and charges 20.00. The box is 80 x 60 x 50 cm, 28 kg gross:
  240 000 / 5000 = 48.00 kg — above 31.5: well founded.
- T3: DPD weighs 40 kg and charges 19.00, but the invoice names no article: no data.
- T4: 20 kg, no charge: not on the tab.
- T5: DPD weighs exactly 31.50 kg — not over the limit — yet charges 17.00. The box is T2's,
  48.00 kg by our weight, over the limit: the charge has no basis even by DPD's own weight. It is
  counted apart from the doubtful ones, which are doubtful by *our* weight (review 4S-3a).

Charged four times, 18.20 + 20.00 + 19.00 + 17.00 = 74.20 PLN; doubtful once, 18.20 PLN; without
basis once, 17.00 PLN.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from tests.modules.logistics_audit.builders import LIMIT_T1 as T1
from tests.modules.logistics_audit.builders import LIMIT_T2 as T2
from tests.modules.logistics_audit.builders import LIMIT_T3 as T3
from tests.modules.logistics_audit.builders import LIMIT_T5 as T5
from tests.modules.logistics_audit.builders import limit_analysis
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.fixture
def run_id(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    return limit_analysis(factory, settings, tmp_path)


def limit_tab(client: TestClient, run_id: int) -> dict[str, Any]:
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/technical-limit")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def test_r112_the_summary_counts_the_charges_and_the_doubtful_ones(
    client: TestClient, run_id: int
) -> None:
    assert limit_tab(client, run_id)["summary"] == {
        "charged": 4,
        "charged_amount": "74.20",
        "unfounded": 1,
        "unfounded_amount": "17.00",
        "doubtful": 1,
        "doubtful_amount": "18.20",
        "no_data": 1,
        "unverifiable": 0,
        "founded": 1,
    }


def test_r112_doubtful_charges_come_first_then_the_unknown_then_the_founded(
    client: TestClient, run_id: int
) -> None:
    rows = limit_tab(client, run_id)["rows"]
    assert [(row["consignment_no"], row["conclusion"]) for row in rows] == [
        (T5, "unfounded"),
        (T1, "doubtful"),
        (T3, "no_data"),
        (T2, "founded"),
    ]


def test_r112_each_row_shows_how_our_weight_is_reached(client: TestClient, run_id: int) -> None:
    [first] = [row for row in limit_tab(client, run_id)["rows"] if row["consignment_no"] == T1]
    assert {
        key: first[key]
        for key in ("article", "dimensions", "gross", "volumetric", "divisor", "expected",
                    "dpd_weight", "limit", "charged")
    } == {
        "article": "SKU-A",
        "dimensions": ["60", "40", "30"],
        "gross": "14.00",
        "volumetric": "14.40",
        "divisor": 5000,
        "expected": "14.40",
        "dpd_weight": "44.52",
        "limit": "31.50",
        "charged": "18.20",
    }  # fmt: skip


def test_r112_without_our_weight_the_row_says_so(client: TestClient, run_id: int) -> None:
    [unknown] = [row for row in limit_tab(client, run_id)["rows"] if row["consignment_no"] == T3]
    assert (unknown["expected"], unknown["article"], unknown["charged"]) == (None, None, "19.00")


def test_r124_the_summary_gives_every_tab_its_figure(client: TestClient, run_id: int) -> None:
    """Overweight: 2 questionable (T5 without basis, T1 doubtful) of 4 charged. Not checked: all
    five shipments — no price list is loaded, so no base price can be checked (R080). By product:
    SKU-A and SKU-B."""
    tabs = client.get(f"/api/logistics-audit/analyses/{run_id}").json()["tabs"]
    assert tabs == {"limit": {"charged": 4, "questionable": 2}, "unchecked": 5, "products": 2}


def test_r045_the_tab_of_an_unknown_analysis_is_not_found(client: TestClient) -> None:
    response = client.get("/api/logistics-audit/analyses/999/technical-limit")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "E1002")
