"""The API behind the main screen's lists and cards: shipments of an analysis (R007, R086, R015).

The synthetic invoice, priced by ``standard_tariff_rules`` ((0; 2] 10.00, (2; 10] 12.00,
(10; 31.5] 26.50 less 33 % = 17.755, invoiced half up as 17.76 PLN; weighing fee 7.00 per parcel),
with every figure worked out by hand:

- S1: 12 kg at 17.76, order REF-7 for TS-SMALL, the order's box 20 x 25 x 50 cm and 4 kg.
  Volumetric 25000 / 6000 = 4.17 kg is above gross but not above the 10 kg floor, so 4 kg is
  expected: +8 kg, +200 %, a discrepancy. The price agrees. At 4 kg the band (2; 10] costs 12.00,
  so 5.76 is disputed. A road fee of 0.41 has no rate (MISSING_TARIFF); a weighing fee of 7.00
  agrees. Total 17.76 + 0.41 + 7.00 = 25.17.
- S2: 1.5 kg at 9.00, article SKU-A missing from the master (MISSING_DATA); 10.00 was due,
  undercharged by 1.00.
- S3: 12.5 kg at 20.00, no article at all (MISSING_DATA); 17.76 was due, overcharged by 2.24,
  that is 2.24 / 17.76 = 12.6 %.
- a pickup request: outside the audit, so outside every list and without a card (R015).

Fictional throughout (R104).
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.i18n import load_catalog as platform_catalog
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.models import Shipment
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_dpd_invoice
from tests.modules.logistics_audit.builders import header, priced_analysis, write_workbook
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

S1, S2, S3 = "3100000000001", "3100000000002", "3100000000003"
PICKUP = "P7600000021"
WEIGHING = "Weighing and weight verification fee"


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    """The application's own database, upgraded by its start-up."""
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


@pytest.fixture
def run_id(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> int:
    return priced_analysis(factory, settings, tmp_path)


def shipment_id(factory: sessionmaker[Session], consignment: str) -> int:
    with factory() as session:
        found = session.scalar(select(Shipment.id).where(Shipment.consignment_no == consignment))
    assert found is not None
    return found


def listed(client: TestClient, run_id: int, **query: Any) -> list[str]:
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/shipments", params=query)
    assert response.status_code == 200
    return [item["consignment_no"] for item in response.json()["shipments"]]


# --- the list ---------------------------------------------------------------------------------


def test_r015_list_holds_the_audited_shipments_without_the_pickup_request(
    client: TestClient, run_id: int
) -> None:
    body = client.get(f"/api/logistics-audit/analyses/{run_id}/shipments").json()
    assert (body["total"], body["page"], body["page_size"]) == (3, 1, 50)
    assert [
        (item["consignment_no"], item["statuses"], item["total_price"], item["dpd_weight"])
        for item in body["shipments"]
    ] == [
        (S1, ["MISSING_TARIFF", "OK", "WEIGHT_DISCREPANCY"], "25.17", "12"),
        (S2, ["MISSING_DATA", "UNDERCHARGE"], "9.00", "1.5"),
        (S3, ["MISSING_DATA", "OVERCHARGE"], "20.00", "12.5"),
    ]
    first = body["shipments"][0]
    assert (
        first["invoice_no"],
        first["service_kind"],
        first["sending_date"],
        first["parcel_count"],
    ) == ("BC00000001", "domestic", "2026-08-20", 1)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({"status": "MISSING_DATA"}, [S2, S3]),
        ({"status": "OVERCHARGE"}, [S3]),
        ({"rule": "disputed"}, [S1]),
        ({"status": "OK", "rule": "base_price"}, [S1]),
        # One verdict must match every filter: S1 is OK on its price and discrepant on its
        # weight, so it is not an OK weight.
        ({"status": "OK", "rule": "weight"}, []),
        ({"rule": "surcharge", "charge": "Road fee"}, [S1]),
        ({"status": "OK", "charge": WEIGHING}, [S1]),
        ({"status": "OK", "charge": "Road fee"}, []),
        ({"charge": "Ineffective collection"}, []),
    ],
)
def test_r087_list_filters_by_status_rule_and_charge_of_one_verdict(
    client: TestClient, run_id: int, query: dict[str, str], expected: list[str]
) -> None:
    assert listed(client, run_id, **query) == expected


def test_r087_list_is_paged(client: TestClient, run_id: int) -> None:
    assert listed(client, run_id, page_size=2) == [S1, S2]
    assert listed(client, run_id, page_size=2, page=2) == [S3]
    body = client.get(
        f"/api/logistics-audit/analyses/{run_id}/shipments", params={"page": 3, "page_size": 2}
    )
    assert (body.json()["total"], body.json()["shipments"]) == (3, [])


@pytest.mark.parametrize(
    "query",
    [{"page": 0}, {"page_size": 0}, {"page_size": 501}, {"status": "FINE"}, {"rule": "colour"}],
)
def test_r045_list_rejects_a_bad_query_with_a_validation_error(
    client: TestClient, run_id: int, query: dict[str, Any]
) -> None:
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/shipments", params=query)
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "E1003"


def test_r045_list_of_an_unknown_analysis_is_not_found(client: TestClient) -> None:
    response = client.get("/api/logistics-audit/analyses/999/shipments")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "E1002")


# --- the card ---------------------------------------------------------------------------------


def card(client: TestClient, run_id: int, shipment: int, language: str = "ru") -> Any:
    response = client.get(
        f"/api/logistics-audit/analyses/{run_id}/shipments/{shipment}",
        headers={"Accept-Language": language},
    )
    assert response.status_code == 200
    return response.json()


def test_r007_card_shows_the_shipment_and_its_invoice_lines(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    body = card(client, run_id, shipment_id(factory, S1))
    shipment = body["shipment"]
    assert (
        shipment["consignment_no"],
        shipment["invoice_no"],
        shipment["service_kind"],
        shipment["service_date"],
        shipment["dpd_weight"],
        shipment["parcel_count"],
        shipment["header_price"],
        shipment["total_price"],
        shipment["customer_ref"],
        shipment["sku"],
        shipment["destination_country"],
    ) == (S1, "BC00000001", "domestic", "2026-08-20", "12", 1, "17.76", "25.17", "REF-7",
          "TS-SMALL", None)  # fmt: skip
    assert [
        (line["charge_type"], line["parcel"], line["is_header"], line["amount"])
        for line in body["charge_lines"]
    ] == [
        ("Domestic services", None, True, "17.76"),
        ("Road fee", S1, False, "0.41"),
        (WEIGHING, S1, False, "7.00"),
    ]


def test_r007_card_lists_every_verdict_with_its_figures(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    verdicts = card(client, run_id, shipment_id(factory, S1))["verdicts"]
    assert [(v["rule"], v["status"], v["reason"], v["charge"]) for v in verdicts] == [
        ("weight", "WEIGHT_DISCREPANCY", "discrepancy_below_floor", None),
        ("base_price", "OK", "ok", None),
        ("disputed", "WEIGHT_DISCREPANCY", "disputed", None),
        ("surcharge", "MISSING_TARIFF", "no_rate", "Road fee"),
        ("line_price", "OK", "ok", WEIGHING),
    ]
    weight, price, disputed, _, weighing = verdicts
    assert (weight["unit"], weight["expected"], weight["actual"], weight["difference"]) == (
        "kg",
        "4",
        "12",
        "8",
    )
    assert (price["unit"], price["expected"], price["tariff_version"]) == (
        "PLN",
        "17.76",
        "TEST-DOMESTIC-A",
    )
    assert (disputed["unit"], disputed["difference"]) == ("PLN", "5.76")
    assert (weighing["expected"], weighing["actual"]) == ("7.00", "7.00")
    assert weight["params"]["divisor"] == 6000


def test_r007_reason_is_written_in_the_language_of_the_request(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    s1 = shipment_id(factory, S1)
    assert card(client, run_id, s1, "ru")["verdicts"][0]["text"] == (
        "Вес DPD 12.00 кг, ожидалось 4.00 кг — вес брутто: объёмный 4.17 кг при делителе 6000 "
        "не учитывается, он не больше 10.00 кг. Разница +8.00 кг (+200.0%)."
    )
    assert card(client, run_id, s1, "en")["verdicts"][0]["text"] == (
        "The DPD weight is 12.00 kg, 4.00 kg was expected, the gross weight: the volumetric "
        "4.17 kg at divisor 6000 does not count, as it is not above 10.00 kg. "
        "Difference +8.00 kg (+200.0%)."
    )
    s3 = card(client, run_id, shipment_id(factory, S3), "ru")["verdicts"]
    assert [v["text"] for v in s3 if v["rule"] == "base_price"] == [
        "Выставлено 20.00 PLN, а по прайсу «TEST-DOMESTIC-A» за вес DPD 12.50 кг "
        "(диапазон 10–31.5 кг) — 17.76 PLN. Переплата 2.24 PLN (12.6%)."
    ]


def test_r007_card_names_the_linked_order_and_product(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    body = card(client, run_id, shipment_id(factory, S1))
    placed = body["order"]
    assert (
        placed["file"],
        placed["file_date"],
        placed["customer_ref"],
        placed["sku"],
        placed["destination_country"],
        placed["postal_code"],
        placed["parcel_weight"],
        (placed["length_cm"], placed["width_cm"], placed["height_cm"]),
        placed["dpd_guarantee"],
    ) == ("All orders 19.08.2026.xlsx", "2026-08-19", "REF-7", "TS-SMALL", "PL", "00-950", "4",
          ("20", "25", "50"), False)  # fmt: skip
    item = body["product"]
    assert (
        item["article_number"],
        item["gross_weight"],
        (item["length_cm"], item["width_cm"], item["height_cm"]),
        item["implausible_dimensions"],
    ) == ("TS-SMALL", "4", ("20", "25", "50"), False)
    # The order and the product are the ones the weight verdict used.
    assert (placed["id"], item["id"]) == (
        body["verdicts"][0]["order_row_id"],
        body["verdicts"][0]["product_id"],
    )


def test_r021i_card_carries_no_recipient_data(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    """The invoice and the order book name a fictional recipient; the card never does."""
    text = str(card(client, run_id, shipment_id(factory, S1)))
    for value in ("Jan Testowy", "Testowo", "Przykladowa", "Anna Fikcyjna", "Zmyslona",
                  "Wymyslowo", "example.invalid", "+48 000"):  # fmt: skip
        assert value not in text


def test_r007_card_without_an_order_says_so(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    body = card(client, run_id, shipment_id(factory, S3))
    assert (body["order"], body["product"]) == (None, None)


def test_r015_pickup_request_has_no_card(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    response = client.get(
        f"/api/logistics-audit/analyses/{run_id}/shipments/{shipment_id(factory, PICKUP)}"
    )
    assert (response.status_code, response.json()["error"]["code"]) == (404, "E1002")


def test_r045_card_of_an_unknown_shipment_or_analysis_is_not_found(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    s1 = shipment_id(factory, S1)
    for path in (
        f"/api/logistics-audit/analyses/{run_id}/shipments/999",
        f"/api/logistics-audit/analyses/999/shipments/{s1}",
    ):
        response = client.get(path)
        assert (response.status_code, response.json()["error"]["code"]) == (404, "E1002")


def test_r086_card_belongs_to_its_own_analysis(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, run_id: int
) -> None:
    """A second analysis judges the same shipment again; each card shows its own verdicts."""
    second = run_analysis(factory, settings)
    s1 = shipment_id(factory, S1)
    first_ids = {v["id"] for v in card(client, run_id, s1)["verdicts"]}
    second_ids = {v["id"] for v in card(client, second, s1)["verdicts"]}
    assert len(first_ids) == len(second_ids) == 5
    assert not first_ids & second_ids


# --- the check's result: problems first, the unchecked apart, search (R109, R110) -------------


def rows(client: TestClient, run_id: int, **query: Any) -> list[dict[str, Any]]:
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/shipments", params=query)
    assert response.status_code == 200
    found: list[dict[str, Any]] = response.json()["shipments"]
    return found


def test_r110_problems_come_most_expensive_first_each_with_its_amount(
    client: TestClient, run_id: int
) -> None:
    """S1 disputes 5.76 by its weight, S3 is overcharged 2.24, S2 undercharged: nothing at stake."""
    found = rows(client, run_id, view="problems")
    assert [(item["consignment_no"], item["at_stake"]) for item in found] == [
        (S1, "5.76"),
        (S3, "2.24"),
        (S2, None),
    ]


def test_r110_every_shipment_carries_its_amount_at_stake(client: TestClient, run_id: int) -> None:
    found = {item["consignment_no"]: item["at_stake"] for item in rows(client, run_id)}
    assert found == {S1: "5.76", S2: None, S3: "2.24"}


@pytest.mark.parametrize(
    ("q", "found"),
    [
        ("REF-7", [S1]),
        ("sku-a", [S2]),
        ("0000003", [S3]),
        (" 3100000000002 ", [S2]),
        ("nothing", []),
        ("%", []),
    ],
)
def test_r109_search_finds_by_number_reference_or_article(
    client: TestClient, run_id: int, q: str, found: list[str]
) -> None:
    """Case and surrounding spaces do not matter; ``%`` is a character, not a wildcard."""
    assert listed(client, run_id, q=q) == found


def test_r109_search_ignores_the_case_of_cyrillic_too(
    client: TestClient, factory: sessionmaker[Session], run_id: int
) -> None:
    """SQLite's own lower() folds only ASCII; a reference in Cyrillic is found in any case."""
    with factory() as session:
        shipment = session.get(Shipment, shipment_id(factory, S3))
        assert shipment is not None
        # "ZAKAZ-9" in Cyrillic capitals, searched in Cyrillic small letters.
        shipment.customer_ref = "\u0417\u0410\u041a\u0410\u0417-9"
        session.commit()
    assert listed(client, run_id, q="\u0437\u0430\u043a\u0430\u0437-9") == [S3]


def test_r110_problems_stay_most_expensive_first_across_pages(
    client: TestClient, run_id: int
) -> None:
    pages = [
        [item["consignment_no"] for item in rows(client, run_id, view="problems", page=page,
                                                 page_size=1)]
        for page in (1, 2, 3)
    ]  # fmt: skip
    assert pages == [[S1], [S3], [S2]]


def test_r109_search_works_within_a_tab(client: TestClient, run_id: int) -> None:
    assert listed(client, run_id, view="problems", q="REF-7") == [S1]


def test_r110_summary_counts_the_problems_and_what_is_at_stake(
    client: TestClient, run_id: int
) -> None:
    """Overpaid 5.76 + 2.24 = 8.00; underpaid 1.00, shown too (owner, 25.09.2026)."""
    summary = client.get(f"/api/logistics-audit/analyses/{run_id}").json()
    assert summary["problems"] == {"shipments": 3, "overpaid": "8.00", "underpaid": "1.00"}
    kinds = {(group["status"], group["rule"], group["charge"]): group["kind"]
             for group in summary["groups"]}  # fmt: skip
    assert kinds[("OVERCHARGE", "base_price", None)] == "problem"
    assert kinds[("MISSING_TARIFF", "surcharge", "Road fee")] == "unchecked"
    assert kinds[("OK", "line_price", WEIGHING)] == "ok"


def test_r045_an_unknown_view_is_a_validation_error(client: TestClient, run_id: int) -> None:
    response = client.get(
        f"/api/logistics-audit/analyses/{run_id}/shipments", params={"view": "all"}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E1003")


# --- sorting and the whole list (R122, R120) ------------------------------------------------
# By hand: S1 12 kg, 25.17 PLN, 5.76 at stake, REF-7; S2 1.5 kg, 9.00, nothing at stake, no
# reference; S3 12.5 kg, 20.00, 2.24 at stake, no reference. An empty value goes last either way;
# equal values keep the invoice's order.


@pytest.mark.parametrize(
    ("sort", "order", "expected"),
    [
        ("weight", "asc", [S2, S1, S3]),
        ("weight", "desc", [S3, S1, S2]),
        ("total", "asc", [S2, S3, S1]),
        ("total", "desc", [S1, S3, S2]),
        ("at_stake", "asc", [S3, S1, S2]),
        ("at_stake", "desc", [S1, S3, S2]),
        ("consignment", "desc", [S3, S2, S1]),
    ],
)
def test_r122_list_sorts_by_a_column_either_way(
    client: TestClient, run_id: int, sort: str, order: str, expected: list[str]
) -> None:
    assert listed(client, run_id, sort=sort, order=order) == expected


def test_r122_sorting_holds_across_pages_and_over_the_tabs_own_order(
    client: TestClient, run_id: int
) -> None:
    """The whole list is sorted, not the page shown; on the problems tab a chosen column
    replaces "most at stake first" (all three have a problem)."""
    assert listed(client, run_id, sort="weight", order="desc", page_size=1, page=2) == [S1]
    assert listed(client, run_id, view="problems", sort="total", order="asc") == [S2, S3, S1]


def test_r120_the_server_always_pages(client: TestClient, run_id: int) -> None:
    """The screen's "all" asks for pages of 500 one after another; the server never returns the
    whole list at once (SECURITY_BASELINE §7): the old ``all`` parameter no longer switches the
    paging off, and a page over 500 rows is refused."""
    url = f"/api/logistics-audit/analyses/{run_id}/shipments"
    body = client.get(url, params={"all": "true", "page_size": 1}).json()
    assert (body["total"], len(body["shipments"])) == (3, 1)
    whole = client.get(url, params={"page_size": 500}).json()
    assert [item["consignment_no"] for item in whole["shipments"]] == [S1, S2, S3]
    too_many = client.get(url, params={"page_size": 501})
    assert (too_many.status_code, too_many.json()["error"]["code"]) == (422, "E1003")


@pytest.mark.parametrize("query", [{"sort": "colour"}, {"sort": "weight", "order": "up"}])
def test_r045_an_unknown_sort_is_a_validation_error(
    client: TestClient, run_id: int, query: dict[str, str]
) -> None:
    response = client.get(f"/api/logistics-audit/analyses/{run_id}/shipments", params=query)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E1003")


def test_r122_the_kind_of_delivery_sorts_by_the_word_shown_not_by_its_code(
    client: TestClient,
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Review 4S-5 [P2]: the column shows a word in the reader's language, so it sorts by that
    word. D1 is domestic, I1 international; with "domestic" named "Zz local" it reads after
    "international" and comes second ascending, first descending."""
    d1, i1 = "3200000000001", "3200000000002"
    path = write_workbook(
        tmp_path / "kinds.xlsx",
        [
            header(d1, "Domestic services", 20.00, 20.00, destination="WA2"),
            header(i1, "Forwarding services", 45.10, 45.10),
        ],
    )
    import_dpd_invoice(factory, settings, path, path.name)
    run = run_analysis(factory, settings)
    # The module's texts are read from the platform catalogue, under the module's prefix.
    monkeypatch.setitem(platform_catalog("en"), "logistics_audit.ui.kind.domestic", "Zz local")
    headers = {"Accept-Language": "en"}
    for order, expected in (("asc", [i1, d1]), ("desc", [d1, i1])):
        response = client.get(
            f"/api/logistics-audit/analyses/{run}/shipments",
            params={"sort": "kind", "order": order},
            headers=headers,
        )
        assert [item["consignment_no"] for item in response.json()["shipments"]] == expected
