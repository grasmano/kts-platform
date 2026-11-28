"""Linking shipments to orders and products (R018, R020, R056, R057i, R064i, R101).

Every expectation follows from the synthetic rows written in each test.
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.models import ImportFile
from app.modules.logistics_audit.services.imports import import_company_orders, import_dpd_invoice
from app.modules.logistics_audit.services.linking import (
    OrderMatch,
    ProductMatch,
    ShipmentLink,
    link_shipments,
)
from tests.modules.logistics_audit.builders import (
    detail,
    header,
    order,
    product,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

# Shipments are sent on 20.08.2026 unless a test says otherwise.
SENT = 20


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    settings.ensure_directories()
    upgrade_database(settings)
    db = create_db_engine(settings)
    yield db
    db.dispose()


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


def shipment(consignment: str, remarks1: str | None, **kwargs: Any) -> dict[str, Any]:
    """A one-row shipment: the header's price is its total."""
    return header(
        consignment, "Forwarding services", 20.00, 20.00, remarks1=remarks1, day=SENT, **kwargs
    )


def load_invoice(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, *rows: dict[str, Any]
) -> None:
    path = write_workbook(tmp_path / f"invoice-{len(list(tmp_path.iterdir()))}.xlsx", list(rows))
    import_dpd_invoice(factory, settings, path, path.name)


def load_orders(
    factory: sessionmaker[Session],
    settings: Settings,
    tmp_path: Path,
    day: str,
    orders: list[dict[str, Any] | None],
    products: list[dict[str, Any]] | None = None,
) -> None:
    name = f"All orders {day}.xlsx"
    path = write_order_book(
        tmp_path / f"{len(list(tmp_path.iterdir()))}-{name}", orders, products or MASTER
    )
    import_company_orders(factory, settings, path, name)


MASTER = [
    product("TS-ALPHA50", 60, 40, 30, 14),
    product("TS-BETA30", 50, 40, 30, 12),
]


def links(factory: sessionmaker[Session], settings: Settings) -> dict[str, dict[str, Any]]:
    """Each link reduced to plain values, read while the session is open."""
    with factory() as session:
        return {
            item.shipment.consignment_no: summary(item)
            for item in link_shipments(session, settings)
        }


def day_of(import_file: ImportFile) -> int:
    assert import_file.file_date is not None
    return import_file.file_date.day


def summary(item: ShipmentLink) -> dict[str, Any]:
    return {
        "order": item.order_match,
        "ref": item.order.customer_ref if item.order else None,
        "order_day": day_of(item.order.import_file) if item.order else None,
        "product": item.product_match,
        "article": item.product.article_number if item.product else None,
        "from": item.article,
        "master_day": day_of(item.product.import_file) if item.product else None,
    }


# --- orders ----------------------------------------------------------------------------------


def test_r056_order_is_found_by_reference_and_brings_its_article(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-100", "TS-BETA30")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-100;;Product;;;;"))
    assert links(factory, settings)["1000000000001"] == {
        "order": OrderMatch.FOUND,
        "ref": "REF-100",
        "order_day": 19,
        "product": ProductMatch.EXACT,
        "article": "TS-BETA30",
        "from": "TS-BETA30",
        "master_day": 19,
    }


@pytest.mark.parametrize(("window", "found"), [(30, True), (19, False)])
def test_r056_order_counts_only_inside_the_window(tmp_path: Path, window: int, found: bool) -> None:
    settings = Settings(data_dir=tmp_path / "var", order_match_window_days=window)
    settings.ensure_directories()
    upgrade_database(settings)
    engine = create_db_engine(settings)
    try:
        sessions = create_session_factory(engine)
        # Sent on 20.08, ordered on 31.07: twenty days apart.
        load_orders(sessions, settings, tmp_path, "31.07.2026", [order("REF-100", "TS-BETA30")])
        load_invoice(sessions, settings, tmp_path, shipment("1000000000001", "REF-100;;x;;;;"))
        result = links(sessions, settings)["1000000000001"]
    finally:
        engine.dispose()
    assert result["order"] is (OrderMatch.FOUND if found else OrderMatch.NOT_FOUND)


def test_r020_order_of_another_carrier_is_not_linked(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(
        factory, settings, tmp_path, "19.08.2026", [order("REF-100", "TS-BETA30", carrier="GLS")]
    )
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-100;;x;;;;"))
    assert links(factory, settings)["1000000000001"]["order"] is OrderMatch.NOT_FOUND


def test_r018_identical_repeats_link_to_the_nearest_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "10.08.2026", [order("REF-100", "TS-BETA30")])
    # Another order beside it, so the two files differ and both are imported (R027).
    load_orders(
        factory,
        settings,
        tmp_path,
        "19.08.2026",
        [order("REF-100", "TS-BETA30"), order("REF-777", "TS-ALPHA50")],
    )
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-100;;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["order"], result["order_day"]) == (OrderMatch.FOUND, 19)


def test_r018_differing_repeats_make_the_link_ambiguous(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "10.08.2026", [order("REF-100", "TS-BETA30")])
    load_orders(
        factory, settings, tmp_path, "19.08.2026", [order("REF-100", "TS-BETA30", weight=15)]
    )
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-100;TS-BETA30;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["order"], result["ref"]) == (OrderMatch.AMBIGUOUS, None)


def test_r018_repeats_differing_outside_weight_link_with_the_field_marked(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # Real case: two copies of one order agree on article, weight and size, but only one asks
    # for DPD Guarantee. The weight check can use it; the guarantee is unknown.
    load_orders(factory, settings, tmp_path, "10.08.2026", [order("REF-100", "TS-BETA30")])
    load_orders(
        factory,
        settings,
        tmp_path,
        "19.08.2026",
        [order("REF-100", "TS-BETA30", guarantee="T")],
    )
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-100;;x;;;;"))
    with factory() as session:
        [item] = link_shipments(session, settings)
        assert (item.order_match, item.order_conflicts) == (
            OrderMatch.FOUND,
            frozenset({"dpd_guarantee"}),
        )


# --- articles and products -------------------------------------------------------------------


def test_r057i_article_from_remarks1_links_without_an_order(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-900", "TS-ALPHA50")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", ";TS-BETA30;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["order"], result["product"], result["article"]) == (
        OrderMatch.NO_REFERENCE,
        ProductMatch.EXACT,
        "TS-BETA30",
    )


def test_r057i_without_an_order_the_nearest_master_is_used(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "01.08.2026", [order("REF-900", "TS-ALPHA50")])
    load_orders(factory, settings, tmp_path, "18.08.2026", [order("REF-901", "TS-ALPHA50")])
    load_orders(factory, settings, tmp_path, "25.08.2026", [order("REF-902", "TS-ALPHA50")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-1;TS-BETA30;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    # 18.08 is two days before the sending date, 25.08 five days after.
    assert (result["order"], result["master_day"]) == (OrderMatch.NOT_FOUND, 18)


@pytest.mark.parametrize("written", ["TSBETA30", "ts-beta30", "BETA30", "beta 30"])
def test_r101_article_written_differently_links_with_a_mark(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, written: str
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-900", "TS-ALPHA50")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", f";{written};x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["product"], result["article"], result["from"]) == (
        ProductMatch.NORMALIZED,
        "TS-BETA30",
        written,
    )


def test_r101_several_candidates_are_not_guessed(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    master = [*MASTER, product("XY-BETA30", 50, 40, 30, 12)]
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-900", "TS-ALPHA50")], master)
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", ";BETA30;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["product"], result["article"]) == (ProductMatch.AMBIGUOUS, None)


def test_r064i_no_article_anywhere(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-900", "TS-ALPHA50")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-1;;x;;;;"))
    assert links(factory, settings)["1000000000001"]["product"] is ProductMatch.NO_ARTICLE


def test_article_missing_from_the_master(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-900", "TS-ALPHA50")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", ";TS-GAMMA99;x;;;;"))
    assert links(factory, settings)["1000000000001"]["product"] is ProductMatch.NOT_FOUND


def test_no_order_files_means_no_master(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", ";TS-BETA30;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["order"], result["product"]) == (
        OrderMatch.NO_REFERENCE,
        ProductMatch.NO_MASTER,
    )


def test_order_and_invoice_naming_different_products_is_a_conflict(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-100", "TS-ALPHA50")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-100;TS-BETA30;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["order"], result["product"], result["article"]) == (
        OrderMatch.FOUND,
        ProductMatch.CONFLICT,
        None,
    )


def test_order_and_invoice_naming_one_product_differently_agree(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-100", "TS-BETA30")])
    load_invoice(factory, settings, tmp_path, shipment("1000000000001", "REF-100;BETA30;x;;;;"))
    result = links(factory, settings)["1000000000001"]
    assert (result["product"], result["article"]) == (ProductMatch.EXACT, "TS-BETA30")


# --- which shipments -------------------------------------------------------------------------


def test_pickup_requests_and_pending_invoices_are_not_linked(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_orders(factory, settings, tmp_path, "19.08.2026", [order("REF-100", "TS-BETA30")])
    pickup = header("P7600000001", "Domestic services", 0, 12, weight=1, parcels=0,
                    destination=None, remarks1="ZLEC_00001", day=SENT)  # fmt: skip
    fee = detail("P7600000001", "Ineffective collection", 12.00)
    load_invoice(
        factory, settings, tmp_path, shipment("1000000000001", "REF-100;;x;;;;"), pickup, fee
    )
    # The same invoice again with other bytes waits for a decision and is not analysed (R028).
    again = shipment("1000000000001", "REF-100;;x;;;;")
    again["id"] = 777
    load_invoice(factory, settings, tmp_path, again, pickup, fee)
    with factory() as session:
        linked = [(item.shipment.consignment_no, item.shipment.import_file_id)
                  for item in link_shipments(session, settings)]  # fmt: skip
    assert linked == [("1000000000001", 2)]
