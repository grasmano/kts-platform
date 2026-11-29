"""The loaded files, their deletion by the person and the retention period (R097, R044).

Fictional data throughout (R092). Two invoice files, each ``standard_invoice``: three shipments,
one of them a pickup request, so two shipments as every screen counts them (R015); they refer to
orders REF-1 and REF-2, articles SKU-A and SKU-B. Two order files with those two orders and a
GLS order — three orders stored each (R020); O1's master has SKU-A and SKU-B, O2's one more
article, so its bytes differ. Three checks:

- check 1 — invoice A with orders O1;
- check 2 — invoice B with orders O2;
- check 3 — invoice A with orders O2.

So invoice A is used by checks 1 and 3, O1 by check 1, B by check 2, O2 by checks 2 and 3.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import ColumnElement, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit import locks
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError
from app.modules.logistics_audit.models import (
    AnalysisRun,
    AuditResult,
    ChargeLine,
    ImportFile,
    OrderRow,
    Product,
    Shipment,
)
from app.modules.logistics_audit.services.analysis import run_analysis
from app.modules.logistics_audit.services.imports import import_company_orders, import_dpd_invoice
from app.modules.logistics_audit.services.retention import delete_files, loaded_files, set_retention
from tests.modules.logistics_audit.builders import (
    order,
    product,
    standard_invoice,
    write_order_book,
    write_workbook,
)
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

NOW = datetime(2026, 9, 30, 12, 0, tzinfo=UTC)


@pytest.fixture
def factory(settings: Settings) -> Iterator[sessionmaker[Session]]:
    upgrade_database(settings)
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


@dataclass(frozen=True)
class Loaded:
    invoice_a: int
    invoice_b: int
    orders_1: int
    orders_2: int
    check_1: int
    check_2: int
    check_3: int


@pytest.fixture
def loaded(factory: sessionmaker[Session], settings: Settings, tmp_path: Path) -> Loaded:
    source = tmp_path / "in"
    source.mkdir()
    a = write_workbook(source / "a.xlsx", standard_invoice("BC00000001"))
    b = write_workbook(source / "b.xlsx", standard_invoice("BC00000002"))
    orders = [
        order("REF-1", "SKU-A"),
        order("REF-2", "SKU-B", country="PL", postal="00-950", weight=28, size=(80, 60, 50)),
        order(1804500001, "SKU-C", carrier="GLS"),
    ]
    master = [product("SKU-A", 60, 40, 30, 14), product("SKU-B", 80, 60, 50, 28)]
    o1 = write_order_book(source / "o1.xlsx", orders, master)
    o2 = write_order_book(source / "o2.xlsx", orders, [*master, product("SKU-D", 10, 10, 10, 1)])
    invoice_a = import_dpd_invoice(factory, settings, a, "BC00000001.xlsx").import_file_id
    invoice_b = import_dpd_invoice(factory, settings, b, "BC00000002.xlsx").import_file_id
    orders_1 = import_company_orders(factory, settings, o1, "All orders 18.08.2026.xlsx")
    orders_2 = import_company_orders(factory, settings, o2, "All orders 19.08.2026.xlsx")
    return Loaded(
        invoice_a,
        invoice_b,
        orders_1.import_file_id,
        orders_2.import_file_id,
        run_analysis(factory, settings, file_ids=[invoice_a, orders_1.import_file_id]),
        run_analysis(factory, settings, file_ids=[invoice_b, orders_2.import_file_id]),
        run_analysis(factory, settings, file_ids=[invoice_a, orders_2.import_file_id]),
    )


def count(factory: sessionmaker[Session], model: type[Any], *where: ColumnElement[bool]) -> int:
    with factory() as session:
        found = session.scalar(select(func.count()).select_from(model).where(*where))
    return found or 0


def stored_copy(factory: sessionmaker[Session], settings: Settings, file_id: int) -> Path:
    with factory() as session:
        sha256 = session.get(ImportFile, file_id).sha256  # type: ignore[union-attr]
    return settings.files_dir / f"{sha256}.xlsx"


# --- the list ----------------------------------------------------------------------------------


def test_r097_the_list_names_each_file_what_it_holds_and_the_checks_that_used_it(
    factory: sessionmaker[Session], loaded: Loaded
) -> None:
    with factory() as session:
        listing = loaded_files(session, now=NOW)
    by_id = {item.id: item for item in listing.files}
    assert set(by_id) == {loaded.invoice_a, loaded.invoice_b, loaded.orders_1, loaded.orders_2}
    a, o2 = by_id[loaded.invoice_a], by_id[loaded.orders_2]
    assert (a.kind, a.name, a.invoices, a.shipments, a.orders, a.day) == (
        "dpd_invoice",
        "BC00000001.xlsx",
        ["BC00000001"],
        2,
        0,
        None,
    )
    assert (o2.kind, o2.name, o2.invoices, o2.shipments, o2.orders, o2.day) == (
        "company_orders",
        "All orders 19.08.2026.xlsx",
        [],
        0,
        3,
        "2026-08-19",
    )
    assert a.analyses == [loaded.check_1, loaded.check_3]
    assert by_id[loaded.orders_1].analyses == [loaded.check_1]
    assert o2.analyses == [loaded.check_2, loaded.check_3]
    assert set(listing.analyses) == {loaded.check_1, loaded.check_2, loaded.check_3}
    # Newest loaded first: the last order file came in last.
    assert listing.files[0].id == loaded.orders_2
    assert listing.retention_days is None
    assert not any(item.expired for item in listing.files)


# --- deletion ----------------------------------------------------------------------------------


def test_r097_deleting_an_invoice_takes_its_shipments_the_checks_that_used_it_and_its_copy(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded
) -> None:
    """Invoice A: its 3 shipment rows (pickup included) and their lines go; checks 1 and 3 go
    with every verdict; check 2, invoice B and both order files stay."""
    copy = stored_copy(factory, settings, loaded.invoice_a)
    kept_copies = {
        stored_copy(factory, settings, file_id)
        for file_id in (loaded.invoice_b, loaded.orders_1, loaded.orders_2)
    }
    lines_of_b = count(
        factory,
        ChargeLine,
        ChargeLine.shipment_id.in_(
            select(Shipment.id).where(Shipment.import_file_id == loaded.invoice_b)
        ),
    )
    results_of_2 = count(factory, AuditResult, AuditResult.analysis_run_id == loaded.check_2)

    deleted = delete_files(factory, settings, [loaded.invoice_a])

    assert (deleted.files, deleted.analyses, deleted.shipments, deleted.orders) == (1, 2, 2, 0)
    assert count(factory, ImportFile, ImportFile.id == loaded.invoice_a) == 0
    assert count(factory, Shipment, Shipment.import_file_id == loaded.invoice_a) == 0
    assert count(factory, ChargeLine) == lines_of_b
    assert count(factory, AnalysisRun) == 1
    assert count(factory, AnalysisRun, AnalysisRun.id == loaded.check_2) == 1
    assert count(factory, AuditResult) == results_of_2 > 0
    assert count(factory, OrderRow) == 6
    assert not copy.exists()
    assert all(path.exists() for path in kept_copies)


def test_r097_a_copy_that_could_not_be_removed_goes_with_the_next_deletion(
    factory: sessionmaker[Session],
    settings: Settings,
    loaded: Loaded,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The database no longer names a file whose copy the disk refused to remove; the copy, with
    its personal data, is not lost from sight: the next deletion removes it (review WP3)."""
    stuck = stored_copy(factory, settings, loaded.invoice_a)
    other = stored_copy(factory, settings, loaded.invoice_b)
    unlink = Path.unlink

    def refusing(path: Path, missing_ok: bool = False) -> None:
        if path == stuck:
            raise PermissionError("locked by another program")
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refusing)
    delete_files(factory, settings, [loaded.invoice_a])
    assert stuck.exists()
    monkeypatch.setattr(Path, "unlink", unlink)
    delete_files(factory, settings, [loaded.invoice_b])
    assert not stuck.exists() and not other.exists()
    assert stored_copy(factory, settings, loaded.orders_1).exists()  # still named: kept


def test_r097_a_folder_that_cannot_be_listed_does_not_fail_a_done_deletion(
    factory: sessionmaker[Session],
    settings: Settings,
    loaded: Loaded,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rows are deleted and journaled before the folder is swept: a disk error there is
    left to the next deletion, not turned into a refusal of this one (review WP3, cycle 2)."""

    def refusing(*_: Any, **__: Any) -> Any:
        raise PermissionError("the disk refuses")

    # Listing the folder and even asking whether it is one (cycle 2).
    for step, file_id in (("iterdir", loaded.invoice_a), ("is_dir", loaded.invoice_b)):
        with monkeypatch.context() as patch:
            patch.setattr(Path, step, refusing)
            deleted = delete_files(factory, settings, [file_id])
        assert deleted.files == 1
        assert count(factory, ImportFile, ImportFile.id == file_id) == 0


def test_r097_deleting_an_order_file_takes_its_orders_and_products_and_its_checks(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded
) -> None:
    """O2: its 3 orders and 3 products go; checks 2 and 3 go; check 1 keeps its verdicts, and
    none of them lost the order or product of O1 it used."""
    with factory() as session:
        used_1 = session.execute(
            select(AuditResult.order_row_id, AuditResult.product_id).where(
                AuditResult.analysis_run_id == loaded.check_1
            )
        ).all()
    assert any(order_id is not None for order_id, _ in used_1)

    deleted = delete_files(factory, settings, [loaded.orders_2])

    assert (deleted.files, deleted.analyses, deleted.shipments, deleted.orders) == (1, 2, 0, 3)
    assert count(factory, OrderRow, OrderRow.import_file_id == loaded.orders_2) == 0
    assert count(factory, Product, Product.import_file_id == loaded.orders_2) == 0
    assert [run for (run,) in _runs(factory)] == [loaded.check_1]
    with factory() as session:
        assert (
            session.execute(
                select(AuditResult.order_row_id, AuditResult.product_id).where(
                    AuditResult.analysis_run_id == loaded.check_1
                )
            ).all()
            == used_1
        )


@pytest.mark.parametrize("points_at", ["shipments", "orders", "products"])
def test_r097_a_check_whose_verdicts_point_into_a_file_goes_with_it_even_unlisted(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded, points_at: str
) -> None:
    """A check of the time before a check kept its files may list a file nowhere, yet its
    verdicts point into it: it goes with the file too, rather than keep verdicts whose shipment,
    order or product vanished. Each way is tried alone: check 1 loses the file from its inputs,
    and for an order file its verdicts keep only the orders or only the products of O1."""
    file_id = loaded.invoice_a if points_at == "shipments" else loaded.orders_1
    rows = {
        "shipments": (
            AuditResult.shipment_id,
            select(Shipment.id).where(Shipment.import_file_id == file_id),
        ),
        "orders": (
            AuditResult.order_row_id,
            select(OrderRow.id).where(OrderRow.import_file_id == file_id),
        ),
        "products": (
            AuditResult.product_id,
            select(Product.id).where(Product.import_file_id == file_id),
        ),
    }
    column, of_file = rows[points_at]
    mine = AuditResult.analysis_run_id == loaded.check_1
    with factory() as session, session.begin():
        run = session.get(AnalysisRun, loaded.check_1)
        assert run is not None
        run.inputs = [item for item in run.inputs if item.id != file_id]
        if points_at == "orders":
            session.execute(update(AuditResult).where(mine).values(product_id=None))
        if points_at == "products":
            session.execute(update(AuditResult).where(mine).values(order_row_id=None))
    assert count(factory, AuditResult, mine, column.in_(of_file)) > 0
    delete_files(factory, settings, [file_id])
    assert count(factory, AnalysisRun, AnalysisRun.id == loaded.check_1) == 0


def test_r097_deleting_several_files_counts_each_check_once(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded
) -> None:
    """A and O2 together: checks 1, 2 and 3 — check 3 used both and counts once."""
    deleted = delete_files(factory, settings, [loaded.invoice_a, loaded.orders_2])
    assert (deleted.files, deleted.analyses, deleted.shipments, deleted.orders) == (2, 3, 2, 3)
    assert count(factory, AnalysisRun) == 0


def test_r044_a_deletion_is_journaled_without_the_file_name(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded
) -> None:
    delete_files(factory, settings, [loaded.invoice_a])
    with factory() as session:
        entry = session.scalars(select(AuditLog).where(AuditLog.action == "import.deleted")).one()
    assert (entry.outcome, entry.object_id) == ("success", str(loaded.invoice_a))
    assert entry.details == {"shipments": 2, "orders": 0, "analyses": 2}
    assert "BC00000001" not in repr(entry.details)


@pytest.mark.parametrize("chosen", ["unknown", "empty"])
def test_r097_a_file_that_is_not_loaded_deletes_nothing(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded, chosen: str
) -> None:
    ids = [loaded.invoice_a, 999_999] if chosen == "unknown" else []
    with pytest.raises(AppError) as refused:
        delete_files(factory, settings, ids)
    assert refused.value.code == ("E2044" if chosen == "unknown" else "E1003")
    assert count(factory, ImportFile) == 4
    assert count(factory, AnalysisRun) == 3


def test_r097_no_deletion_while_a_check_runs(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded
) -> None:
    held = locks.attempt(create_session_factory(create_db_engine(None)), locks.ANALYSIS)
    with held as taken:
        assert taken
        with pytest.raises(AppError) as refused:
            delete_files(factory, settings, [loaded.invoice_a])
    assert refused.value.code == "E2050"
    assert count(factory, ImportFile) == 4


# --- the retention period ----------------------------------------------------------------------


def test_r097_the_retention_period_marks_older_files_and_deletes_nothing_by_itself(
    factory: sessionmaker[Session], settings: Settings, loaded: Loaded
) -> None:
    """30 days: A loaded 31 days ago is older; O1 exactly 30 days ago is not; the rest today."""
    with factory() as session, session.begin():
        for file_id, age in ((loaded.invoice_a, 31), (loaded.orders_1, 30)):
            session.execute(
                update(ImportFile)
                .where(ImportFile.id == file_id)
                .values(imported_at=NOW - timedelta(days=age))
            )
    assert set_retention(factory, settings, " 30 ") == 30
    with factory() as session:
        listing = loaded_files(session, now=NOW)
    assert listing.retention_days == 30
    assert {item.id for item in listing.files if item.expired} == {loaded.invoice_a}
    assert count(factory, ImportFile) == 4


def test_r097_an_empty_retention_period_clears_it(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    set_retention(factory, settings, "365")
    assert set_retention(factory, settings, "  ") is None
    with factory() as session:
        assert loaded_files(session, now=NOW).retention_days is None
        actions = session.scalars(
            select(AuditLog.action).where(AuditLog.action.like("retention.%"))
        ).all()
    assert actions == ["retention.changed", "retention.cleared"]


# "²" and the Arabic-Indic three are digits to str.isdigit() but not to int() (review WP3).
@pytest.mark.parametrize("text", ["abc", "0", "-5", "1.5", "36501", "²", "٣٠"])
def test_r046_a_retention_period_that_is_not_whole_days_is_refused(
    factory: sessionmaker[Session], settings: Settings, text: str
) -> None:
    """Whole days, 1 to 36 500 (a hundred years)."""
    with pytest.raises(AppError) as refused:
        set_retention(factory, settings, text)
    assert refused.value.code == "E2049"


def _runs(factory: sessionmaker[Session]) -> list[tuple[int]]:
    with factory() as session:
        return [(run,) for run in session.scalars(select(AnalysisRun.id).order_by(AnalysisRun.id))]


# --- the settings screen's API -----------------------------------------------------------------


def test_r097_the_api_lists_files_sets_the_period_and_deletes(
    client: TestClient, settings: Settings, tmp_path: Path
) -> None:
    path = write_workbook(tmp_path / "a.xlsx", standard_invoice())
    with path.open("rb") as handle:
        uploaded = client.post(
            "/api/logistics-audit/imports", files={"file": ("BC00000001.xlsx", handle)}
        ).json()
    shown = client.get("/api/logistics-audit/settings/files").json()
    assert shown["retention_days"] is None
    assert [(item["id"], item["name"], item["expired"]) for item in shown["files"]] == [
        (uploaded["id"], "BC00000001.xlsx", False)
    ]
    assert (
        client.put("/api/logistics-audit/settings/retention", json={"days": "90"}).json()[
            "retention_days"
        ]
        == 90
    )
    answer = client.request(
        "DELETE", "/api/logistics-audit/settings/files", json={"files": [uploaded["id"]]}
    )
    assert answer.json()["deleted"] == {"files": 1, "analyses": 0, "shipments": 2, "orders": 0}
    assert answer.json()["files"] == []


def test_r097_the_api_refuses_another_sites_page_and_a_bad_period(client: TestClient) -> None:
    foreign = {"Origin": "http://evil.example"}
    refused = client.request(
        "DELETE", "/api/logistics-audit/settings/files", json={"files": [1]}, headers=foreign
    )
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "E1004")
    bad = client.put("/api/logistics-audit/settings/retention", json={"days": "soon"})
    assert (bad.status_code, bad.json()["error"]["code"]) == (422, "E2049")
