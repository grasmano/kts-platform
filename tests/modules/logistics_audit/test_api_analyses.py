"""The API behind the main screen: saved analyses and the summary of one (R085, R087, R054).

The synthetic invoice, priced by ``standard_tariff_rules`` ((0; 2] 10.00, (2; 10] 12.00,
(10; 31.5] 17.76 PLN), with every amount worked out by hand:

- A: 12.5 kg at 17.76 — agrees; plus a road fee of 0.41 without a rate (MISSING_TARIFF);
- B: 12.5 kg at 20.00 — overcharged by 2.24;
- C: 1.5 kg at 9.00 — undercharged by 1.00;
- D: 12 kg at 17.76, article TS-SMALL: the company's weight is 4 kg gross (volumetric 4.17 kg at
  6000 is not above the 10 kg floor) — 17.76 against 12.00, 5.76 in DPD's favour;
- E: 9 kg at 12.00, article TS-HEAVY: 20 kg gross — 12.00 against 17.76, 5.76 in ours;
- a pickup request of 12.00: part of the invoice total, outside the audit (R015).

Invoice total: 18.17 + 20.00 + 9.00 + 17.76 + 12.00 + 12.00 = 88.93. A, B and C carry an article
missing from the master, so their weight is MISSING_DATA. Fictional throughout (R104).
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
from app.modules.logistics_audit.services.reference import mark_reference
from app.modules.logistics_audit.services.tariffs import activate_tariff, load_tariff
from tests.modules.logistics_audit.builders import (
    detail,
    header,
    order,
    product,
    standard_tariff_rules,
    write_order_book,
    write_tariff_csv,
    write_workbook,
)
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

MASTER = [product("TS-SMALL", 20, 25, 50, 4), product("TS-HEAVY", 40, 40, 40, 20)]


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    """The application's own database, upgraded by its start-up."""
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


def domestic(
    consignment: str, weight: float, price: float, article: str = "SKU-A"
) -> list[dict[str, Any]]:
    return [
        header(
            consignment,
            "Domestic services",
            price,
            price,
            weight=weight,
            destination="WA2",
            remarks1=f";{article};x;;;;",
        )
    ]


def invoice_rows() -> list[dict[str, Any]]:
    a = domestic("1100000000001", 12.5, 17.76)
    a[0]["Total_Price"] = 18.17
    a.append(detail("1100000000001", "Road fee||1100000000001", 0.41))
    pickup = header(
        "P7600000011",
        "Domestic services",
        0,
        12,
        weight=1,
        parcels=0,
        destination=None,
        remarks1="ZLEC_00011",
    )
    return [
        *a,
        *domestic("1100000000002", 12.5, 20.00),
        *domestic("1100000000003", 1.5, 9.00),
        *domestic("1100000000004", 12, 17.76, "TS-SMALL"),
        *domestic("1100000000005", 9, 12.00, "TS-HEAVY"),
        pickup,
        detail("P7600000011", "Ineffective collection", 12.00),
    ]


def analysed(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    tariff = write_tariff_csv(tmp_path / "domestic.csv", standard_tariff_rules())
    activate_tariff(factory, settings, load_tariff(factory, settings, tariff).version_id)
    book = write_order_book(tmp_path / "orders.xlsx", [order("REF-1", "TS-SMALL")], MASTER)
    import_company_orders(factory, settings, book, "All orders 19.08.2026.xlsx")
    path = write_workbook(tmp_path / "invoice.xlsx", invoice_rows())
    import_dpd_invoice(factory, settings, path, path.name)
    return run_analysis(factory, settings)


def test_r087_summary_shows_the_invoice_total_the_disputed_amounts_and_the_statuses(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    run_id = analysed(factory, settings, tmp_path)
    response = client.get(f"/api/logistics-audit/analyses/{run_id}")
    assert response.status_code == 200
    body = response.json()
    assert (body["id"], body["is_reference"], body["versions"]) == (
        run_id,
        False,
        ["TEST-DOMESTIC-A"],
    )
    assert body["invoices"] == [{"invoice_no": "BC00000001", "total": "88.93"}]
    assert (body["invoice_total"], body["shipments"]) == ("88.93", 5)
    # Weight: DPD's heavier weight costs 5.76 more on D, the lighter one 5.76 less on E.
    assert body["disputed_weight"] == {"dpd_favour": "5.76", "our_favour": "5.76", "shipments": 2}
    assert body["price"] == {"overcharge": "2.24", "undercharge": "1.00"}
    # A shipment counts once under every status it has.
    assert body["shipments_by_status"] == {
        "OK": 3,
        "OVERCHARGE": 1,
        "UNDERCHARGE": 1,
        "WEIGHT_DISCREPANCY": 2,
        "MISSING_DATA": 3,
        "MISSING_TARIFF": 1,
    }
    assert body["verdicts_by_status"] == {
        "OK": 3,
        "OVERCHARGE": 1,
        "UNDERCHARGE": 1,
        "WEIGHT_DISCREPANCY": 4,
        "MISSING_DATA": 3,
        "MISSING_TARIFF": 1,
    }


def test_r087_groups_split_verdicts_by_status_rule_and_charge(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    run_id = analysed(factory, settings, tmp_path)
    groups = client.get(f"/api/logistics-audit/analyses/{run_id}").json()["groups"]
    assert sorted(
        (item["status"], item["rule"], item["charge"], item["verdicts"], item["shipments"])
        for item in groups
    ) == sorted(
        [
            ("MISSING_DATA", "weight", None, 3, 3),
            ("MISSING_TARIFF", "surcharge", "Road fee", 1, 1),
            ("OK", "base_price", None, 3, 3),
            ("OVERCHARGE", "base_price", None, 1, 1),
            ("UNDERCHARGE", "base_price", None, 1, 1),
            ("WEIGHT_DISCREPANCY", "weight", None, 2, 2),
            ("WEIGHT_DISCREPANCY", "disputed", None, 2, 2),
        ]
    )


def test_r085_saved_analyses_are_listed_newest_first_with_their_versions(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    first = analysed(factory, settings, tmp_path)
    second = run_analysis(factory, settings)
    mark_reference(factory, settings, first)
    body = client.get("/api/logistics-audit/analyses").json()
    assert [
        (item["id"], item["is_reference"], item["versions"], item["shipments"], item["flagged"])
        for item in body["analyses"]
    ] == [
        (second, False, ["TEST-DOMESTIC-A"], 5, 5),
        (first, True, ["TEST-DOMESTIC-A"], 5, 5),
    ]
    assert body["analyses"][0]["performed_at"] >= body["analyses"][1]["performed_at"]


def test_r045_unknown_analysis_is_a_not_found_error(client: TestClient) -> None:
    response = client.get("/api/logistics-audit/analyses/999", headers={"Accept-Language": "ru"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "E1002"


def test_r085_no_analyses_yet_is_an_empty_list(client: TestClient) -> None:
    assert client.get("/api/logistics-audit/analyses").json() == {"analyses": []}
