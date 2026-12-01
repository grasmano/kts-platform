"""Catalogue synchronisation on a synthetic Erply (ERP-02, ERP-06, ERP-08, ERP-09, D-53, D-59).

The fake answers by request and parameters, in the documented shape. Runs go through the
application's own database role (kts_web), as in the worker.
"""

import json
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Brand, Product, Supplier, Warehouse
from app.core.audit.journal import Actor
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.db import create_session_factory
from app.core.errors import AppError
from app.core.jobs import JobContext
from app.core.security.secret_box import SecretBox
from app.integrations.erply.client import ErplyClient
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import DatasetFreshness, RawRecord, SyncError, SyncRun
from app.integrations.erply.sync import catalog, engine, jobs
from tests.conftest import TEST_SECRET_KEYS

pytestmark = pytest.mark.db


@pytest.fixture(autouse=True)
def erply_account(engine: Engine) -> None:
    """Working credentials of the synthetic account: a run starts only with them (review WP4)."""
    from app.core.audit.journal import Actor as _Actor
    from app.core.credentials import service as _credentials
    from app.core.security.secret_box import SecretBox as _Box
    from tests.conftest import TEST_SECRET_KEYS as _KEYS

    with Session(engine) as db:
        if _credentials.active(db, "erply") is None:
            _credentials.replace(
                db,
                _Box.parse(_KEYS),
                _Actor(user_id=None, login="test"),
                "erply",
                _credentials.Credentials("123456", "reader", "pw"),
            )
            db.commit()


Answer = dict[str, Any]


def ok(records: list[Answer], total: int | None = None, at: int = 1_800_000_000) -> Answer:
    status: Answer = {"responseStatus": "ok", "errorCode": 0, "requestUnixTime": at}
    if total is not None:
        status["recordsTotal"] = total
    return {"status": status, "records": records}


def product(pid: int, **extra: Any) -> Answer:
    return {
        "productID": pid,
        "code": f"SKU-{pid}",
        "name": f"Heater {pid}",
        "brandID": 18,
        "supplierID": 501,
        "status": "ACTIVE",
        "active": 1,
        "netWeight": Decimal("12.5"),
        "purchasePrice": Decimal("99.90"),
        "reorderMultiple": 4,
        "addedByUsername": "employee.name",  # not on the allow-list
        **extra,
    }


class Erply:
    """A synthetic account: data per request; ``fail`` makes one request fail once."""

    def __init__(self) -> None:
        self.warehouses = [
            {"warehouseID": 1, "name": "Main", "code": "W1"},
            {"warehouseID": 2, "name": "Poland", "code": "W2"},
        ]
        self.brands = [{"brandID": 18, "name": "Brand A"}, {"brandID": 19, "name": "Brand B"}]
        self.products = [product(i) for i in range(1, 6)]
        self.archived = [product(9, active=0, status="ARCHIVED")]
        self.deleted: list[int] = []
        self.fail: str | None = None
        self.fail_times = 0
        self.calls: list[dict[str, str]] = []

    def __call__(self, url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
        sent = {k: v[0] for k, v in parse_qs(body.decode()).items()}
        self.calls.append(sent)
        request = sent["request"]
        if request == self.fail and self.fail_times > 0:
            self.fail_times -= 1
            return 503, b""
        return 200, json.dumps(self.answer(request, sent), default=str).encode()

    def answer(self, request: str, sent: dict[str, str]) -> Answer:
        page = int(sent.get("pageNo", 1))
        size = int(sent.get("recordsOnPage", 20))
        if request == "verifyUser":
            return ok([{"sessionKey": "s", "sessionLength": 3600}])
        if request == "getWarehouses":
            return ok(self.warehouses)
        if request == "getBrands":
            return ok(self.brands[(page - 1) * size : page * size], total=len(self.brands))
        if request == "getProductGroups":
            return ok(
                [
                    {
                        "productGroupID": 5,
                        "name": "Heating",
                        "parentGroupID": 0,
                        "subGroups": [{"productGroupID": 6, "name": "Boilers"}],
                    }
                ]
            )
        if request == "getProductCategories":
            return ok(
                [{"productCategoryID": 7, "productCategoryName": "Water", "parentCategoryID": 0}]
            )
        if request == "getSuppliers":
            suppliers = [
                {"supplierID": 501, "supplierType": "COMPANY", "companyName": "Factory One"},
                {
                    "supplierID": 502,
                    "supplierType": "PERSON",
                    "fullName": "Private Person",
                    "firstName": "Private",
                    "lastName": "Person",
                },
            ]
            return ok(suppliers[(page - 1) * size : page * size], total=len(suppliers))
        if request == "getProducts":
            source = self.archived if sent.get("active") == "0" else self.products
            return ok(source[(page - 1) * size : page * size], total=len(source))
        if request == "getUserOperationsLog":
            return ok(
                [
                    {"logID": n, "itemID": i, "tableName": "products"}
                    for n, i in enumerate(self.deleted, 1)
                ]
            )
        raise AssertionError(request)


@pytest.fixture
def factory(app_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(app_engine)


def client(erply: Erply) -> ErplyClient:
    return ErplyClient(
        credentials.Credentials("123456", "reader", "pw"), erply, sleep=lambda _s: None
    )


def sync(factory: sessionmaker[Session], erply: Erply, mode: str = "full") -> int:
    return engine.run(factory, client(erply), "catalog", mode, catalog.sync_catalog)


def test_a_full_run_fills_the_catalogue_with_allowed_fields_only(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = Erply()
    run_id = sync(factory, erply)
    with Session(engine) as db:
        assert [w.name for w in db.scalars(select(Warehouse).order_by(Warehouse.external_id))] == [
            "Main",
            "Poland",
        ]
        assert db.scalars(select(Brand)).all()
        # Companies only: a private supplier is not stored (D-19).
        assert [s.name for s in db.scalars(select(Supplier))] == ["Factory One"]
        products = {p.external_id: p for p in db.scalars(select(Product))}
        assert sorted(products) == [1, 2, 3, 4, 5, 9]
        one = products[1]
        assert (one.code, one.brand_external_id, one.supplier_external_id) == ("SKU-1", 18, 501)
        assert one.net_weight == Decimal("12.5") and one.purchase_price == Decimal("99.90")
        assert one.reorder_multiple == Decimal("4") and one.active
        assert not products[9].active and products[9].status == "ARCHIVED"
        raw = db.scalars(select(RawRecord).where(RawRecord.dataset == "products")).all()
        assert len(raw) == 6
        assert all("addedByUsername" not in r.payload for r in raw)
        assert not db.scalars(
            select(RawRecord).where(RawRecord.dataset == "suppliers", RawRecord.source_key == "502")
        ).all()
        run = db.get(SyncRun, run_id)
        assert run is not None and run.status == "succeeded" and run.cursor == {}
        fresh = db.get(DatasetFreshness, "catalog")
        assert fresh is not None and fresh.last_status == "succeeded"
        assert fresh.erply_since == 1_800_000_000 and fresh.last_full_at is not None


def test_a_rerun_creates_no_duplicates_and_marks_what_erply_no_longer_returns(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = Erply()
    sync(factory, erply)
    with Session(engine) as db:
        ids_before = {p.external_id: p.id for p in db.scalars(select(Product))}
    erply.products = erply.products[:4]
    erply.warehouses = erply.warehouses[:1]
    sync(factory, erply)
    with Session(engine) as db:
        products = {p.external_id: p for p in db.scalars(select(Product))}
        assert {k: p.id for k, p in products.items()} == ids_before  # same rows, same ids
        assert products[5].missing_since is not None and products[1].missing_since is None
        assert db.scalars(select(Warehouse).where(Warehouse.external_id == 2)).one().missing_since
    erply.products.append(product(5))
    sync(factory, erply)
    with Session(engine) as db:
        assert (
            db.scalars(select(Product).where(Product.external_id == 5)).one().missing_since is None
        )


def test_an_incremental_run_uses_changed_since_and_the_deletion_log(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = Erply()
    sync(factory, erply)
    erply.products = [product(2, name="Heater 2 new")]
    erply.archived = []
    erply.deleted = [3]
    sync(factory, erply, "incremental")
    sent = [c for c in erply.calls if c["request"] in {"getProducts", "getUserOperationsLog"}][-3:]
    assert all(c.get("changedSince") == "1800000000" for c in sent if c["request"] == "getProducts")
    assert sent[-1]["addedFrom"] == "1800000000" and sent[-1]["tableName"] == "products"
    with Session(engine) as db:
        products = {p.external_id: p for p in db.scalars(select(Product))}
        assert products[2].name == "Heater 2 new"
        assert products[3].missing_since is not None
        # Not returned by an incremental run is not missing.
        assert products[4].missing_since is None


def test_a_failed_run_is_journalled_and_the_next_one_resumes_where_it_stopped(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = Erply()
    erply.fail = "getProducts"
    erply.fail_times = 4  # the first try and every retry of the client
    with pytest.raises(AppError) as failed:
        sync(factory, erply)
    assert failed.value.code == ErplyError.UNREACHABLE
    with Session(engine) as db:
        run = db.scalars(select(SyncRun)).one()
        assert (run.status, run.error_code, run.step) == ("failed", "E3008", "getProducts:current")
        assert run.cursor["done:warehouses"] and run.cursor["done:suppliers"]
        fresh = db.get(DatasetFreshness, "catalog")
        assert fresh is not None and fresh.last_status == "failed" and fresh.last_success_at is None
    before = len(erply.calls)
    sync(factory, erply)
    resumed = [c["request"] for c in erply.calls[before:]]
    # Steps whose conclusions ("missing" marks) were dropped with the failed run are read again
    # (verification review WP4, cycle 8); the products step resumes from its start.
    assert "getWarehouses" in resumed and "getSuppliers" in resumed
    assert "getProducts" in resumed


def test_a_bad_record_is_skipped_and_counted_the_rest_goes_on(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    erply = Erply()
    erply.products[1]["netWeight"] = "not a number"
    erply.products[2]["purchasePrice"] = Decimal("1.1234567")  # more digits than kept
    run_id = sync(factory, erply)
    with Session(engine) as db:
        assert sorted(p.external_id for p in db.scalars(select(Product))) == [1, 4, 5, 9]
        errors = db.scalars(select(SyncError).where(SyncError.sync_run_id == run_id)).all()
        assert sorted((e.record_key, e.code) for e in errors) == [
            ("2", "bad:netWeight"),
            ("3", "bad:purchasePrice"),
        ]


def test_the_job_needs_the_rights_mark_for_its_environment(
    engine: Engine, factory: sessionmaker[Session]
) -> None:
    box = SecretBox.parse(TEST_SECRET_KEYS)
    actor = Actor(user_id=None, login="test")
    erply = Erply()
    handler = jobs.make_handler("catalog", box, "dev", erply, sleep=lambda _s: None)

    def run_job() -> None:
        with factory() as db:
            handler(
                JobContext(session=db, job_id=1, job_type="erply.catalog", params={"mode": "full"})
            )
            db.commit()

    with Session(engine) as db:
        credentials.replace(db, box, actor, "erply", credentials.Credentials("123456", "r", "pw"))
        db.commit()
    with pytest.raises(AppError) as unmarked:
        run_job()
    assert unmarked.value.code == ErplyError.RIGHTS_NOT_MARKED and erply.calls == []
    with Session(engine) as db:
        credentials.set_mark(db, actor, "erply", RightsMark.DEVELOPMENT, 2)
        db.commit()
    run_job()
    assert erply.calls and erply.calls[0]["request"] == "verifyUser"
    assert jobs.rights_allowed("development", "prod") is False
    assert jobs.rights_allowed("verified", "prod") is True
    assert jobs.rights_allowed("none", "dev") is False


def test_the_worker_knows_the_erply_jobs() -> None:
    from app.worker import build_registry
    from tests.conftest import test_settings

    assert "erply.catalog" in build_registry(test_settings()).handlers
    assert "erply.catalog" not in build_registry().handlers
