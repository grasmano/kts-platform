"""The "By product" tab: one product, our weight and the spread of DPD's weights (R113).

The owner (29.09.2026): the same large boiler is billed at different weights in different
shipments. Worked out by hand, fictional throughout (R104). International divisor 5000, domestic
6000 with volumetric weight counted only above 10 kg (R058, R103); a discrepancy needs more than
1 kg and more than 10 % (R100); the technical limit is 31.50 kg, strictly above (R061).

SKU-A — box 60 x 40 x 30 cm, 14 kg:
- P1 international, DPD 44.52 kg, limit charged 18.20: ours 72 000 / 5000 = 14.40 kg — a
  discrepancy; ours is not over 31.50, DPD's is: doubtful.
- P2 international, DPD 43.10 kg, limit charged 18.00: ours 14.40 — discrepancy, doubtful.
- P3 international, DPD 15.00 kg, no charge: ours 14.40, +0.60 kg — within 1 kg: in order.
- P6 domestic, DPD 22.34 kg: 72 000 / 6000 = 12.00 kg volumetric, over 10 kg but under the
  14 kg gross, so ours is 14.00; +8.34 kg, +59.6 % — a discrepancy.
  Four shipments; ours 14.00 to 14.40; DPD 15.00 to 44.52, on average
  (44.52 + 43.10 + 15.00 + 22.34) / 4 = 124.96 / 4 = 31.24; three discrepancies; two limit
  charges, both doubtful. Spread of DPD's weight 44.52 - 15.00 = 29.52.
SKU-B — box 80 x 60 x 50 cm, 28 kg:
- P4 international, DPD 48 kg, limit charged 20.00: ours 240 000 / 5000 = 48.00 — in order,
  founded. One shipment; spread 0.
P5 names no article: it belongs to no product.

Products with the widest spread of DPD's weight come first; a product's shipments are listed
side by side, DPD's heaviest first.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_company_orders, import_dpd_invoice
from tests.modules.logistics_audit.builders import (
    detail,
    header,
    order,
    product,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

P1, P2, P3, P4, P5, P6 = (f"420000000000{n}" for n in range(1, 7))
LIMIT = "Exceeding the technical limitations"


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


def international(
    consignment: str, weight: float, remarks1: str, limit: float | None = None
) -> list[dict[str, Any]]:
    extra = limit or 0
    rows = [
        header(consignment, "Forwarding services", 45.10, round(45.10 + extra, 2), weight=weight,
               remarks1=remarks1),
    ]  # fmt: skip
    if limit is not None:
        rows.append(detail(consignment, f"{LIMIT}||{consignment}", limit))
    return rows


@pytest.fixture
def run_id(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    box_a: dict[str, Any] = {"weight": 14, "size": (60, 40, 30)}
    book = write_order_book(
        tmp_path / "orders.xlsx",
        [
            order("REF-1", "SKU-A", **box_a),
            order("REF-2", "SKU-A", **box_a),
            order("REF-3", "SKU-A", **box_a),
            order("REF-4", "SKU-B", weight=28, size=(80, 60, 50)),
            order("REF-6", "SKU-A", country="PL", **box_a),
        ],
        [product("SKU-A", 60, 40, 30, 14), product("SKU-B", 80, 60, 50, 28)],
    )
    import_company_orders(factory, settings, book, "All orders 19.08.2026.xlsx")
    rows = [
        *international(P1, 44.52, "REF-1;SKU-A;Fictional boiler;;;;", 18.20),
        *international(P2, 43.10, "REF-2;SKU-A;Fictional boiler;;;;", 18.00),
        *international(P3, 15.00, "REF-3;SKU-A;Fictional boiler;;;;"),
        *international(P4, 48, "REF-4;SKU-B;Fictional boiler XL;;;;", 20.00),
        *international(P5, 20, ";;x;;;;"),
        header(P6, "Domestic services", 20.00, 20.00, weight=22.34, destination="WA2",
               remarks1="REF-6;SKU-A;Fictional boiler;;;;"),
    ]  # fmt: skip
    path = write_workbook(tmp_path / "invoice.xlsx", rows)
    import_dpd_invoice(factory, settings, path, path.name)
    return run_analysis(factory, settings)


def products_tab(client: TestClient, run_id: int) -> dict[str, Any]:
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/products")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def test_r113_each_product_has_our_weight_and_the_spread_of_dpd_weights(
    client: TestClient, run_id: int
) -> None:
    summary = [
        {key: value for key, value in item.items() if key != "shipments_list"}
        for item in products_tab(client, run_id)["products"]
    ]
    assert summary == [
        {
            "article": "SKU-A",
            "shipments": 4,
            "ours_min": "14.00",
            "ours_max": "14.40",
            "dpd_min": "15.00",
            "dpd_avg": "31.24",
            "dpd_max": "44.52",
            "discrepancies": 3,
            "limit_charged": 2,
            "limit_doubtful": 2,
        },
        {
            "article": "SKU-B",
            "shipments": 1,
            "ours_min": "48.00",
            "ours_max": "48.00",
            "dpd_min": "48.00",
            "dpd_avg": "48.00",
            "dpd_max": "48.00",
            "discrepancies": 0,
            "limit_charged": 1,
            "limit_doubtful": 0,
        },
    ]


def test_r113_a_product_lists_its_shipments_side_by_side_heaviest_first(
    client: TestClient, run_id: int
) -> None:
    first = products_tab(client, run_id)["products"][0]
    assert [
        (
            item["consignment_no"],
            item["service_kind"],
            item["dpd_weight"],
            item["expected"],
            item["discrepancy"],
            item["limit_charged"],
            item["limit_conclusion"],
        )
        for item in first["shipments_list"]
    ] == [
        (P1, "international", "44.52", "14.40", True, "18.20", "doubtful"),
        (P2, "international", "43.10", "14.40", True, "18.00", "doubtful"),
        (P6, "domestic", "22.34", "14.00", True, None, None),
        (P3, "international", "15.00", "14.40", False, None, None),
    ]
    assert all(isinstance(item["shipment_id"], int) for item in first["shipments_list"])


def test_r113_a_shipment_without_a_product_is_counted_apart(
    client: TestClient, run_id: int
) -> None:
    assert products_tab(client, run_id)["without_product"] == 1


def test_r045_the_tab_of_an_unknown_analysis_is_not_found(client: TestClient) -> None:
    response = client.get("/api/logistics-audit/analyses/999/products")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "E1002")
