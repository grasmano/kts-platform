"""Orders screens (WP7 slice 6; ORD-04, ORD-06; O04, O06, O07, O09, O10). World of the run tests at
1 March 2027 08:00; SKU-1 packed at 0.5 m³ and 5 kg; container "40HC" 60 m³ / 20 000 kg as the
default; a current full result of SKU-1 recommends 120 with the deadline on 10 March."""

import secrets
from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.catalog.models import Product
from app.core import settings_store
from app.core.audit.models import AuditLog
from app.integrations.erply.models import PurchaseLine
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.services import logistics, orders, reference, sku
from app.modules.supply_planner.services import run as planning_run
from tests.integration.conftest import make_person, post_form, sign_in
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
LIST = "/supply-planner/orders"


@pytest.fixture(autouse=True)
def at_now() -> Iterator[None]:
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        yield


@pytest.fixture
def order_id(engine: Engine, factory: sessionmaker[Session], world: dict[str, int]) -> int:
    """A full run, then the draft built from it."""
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        sku.save(
            db,
            ACTOR,
            world["product"],
            sku.SkuValues(plant.factory_id, None, None, D("0.5"), D(5), None, None, "active"),
            MANUAL,
            "x",
        )
        _, container = reference.save_container_type(
            db,
            ACTOR,
            None,
            reference.ContainerValues("40HC", D(60), D(20000), None, True),
            MANUAL,
            "x",
        )
        settings_store.change(
            db, ACTOR, "supply_planner.default_container_type", str(container), None
        )
        db.commit()
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        (route,) = logistics.current_routes(db)
        current = planning_run.current_result(db, world["product"], world["main"])
        assert current is not None
        state = domain.State(
            domain.DRAFT,
            container,
            route.route_id,
            date(2027, 4, 23),
            (domain.Line(world["product"], D(120), D(100), D(120), result_id=current.id),),
            1,
        )
        found = orders.create(
            db, ACTOR, plant.factory_id, world["main"], date(2027, 3, 8), state, "built"
        )
        db.commit()
        return found


def form(**fields: str) -> dict[str, str]:
    return {"reason": "Review fix check", "submission": secrets.token_urlsafe(24), **fields}


def page(client: TestClient, order: int) -> str:
    return f"{LIST}/{order}"


def version_of(engine: Engine, order: int) -> str:
    with Session(engine) as db:
        return str(orders.get(db, order).version.id)  # type: ignore[union-attr]


def test_a_viewer_sees_the_list_and_the_order_but_changes_nothing(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int
) -> None:
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    assert client.get(LIST).status_code == 200
    shown = client.get(page(client, order_id))
    assert shown.status_code == 200 and f"SP-{order_id:06d}" in shown.text
    assert 'action="/supply-planner/orders/' not in shown.text  # no form for a viewer
    answer = post_form(
        client,
        page(client, order_id),
        f"{page(client, order_id)}/eta",
        form(version=version_of(engine, order_id), eta="2027-05-10"),
    )
    assert answer.status_code == 403


def test_o04_edit_add_and_remove_are_versions_with_author_and_reason(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int, world: dict[str, int]
) -> None:
    """Edit 120 → 144; remove without a reason — refused by the form; with a reason — saved.
    Each is a version by "planner" with its reason (O04)."""
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    base = page(client, order_id)
    edited = post_form(
        client,
        base,
        f"{base}/lines",
        form(
            version=version_of(engine, order_id), product_id=str(world["product"]), quantity="144"
        ),
    )
    assert edited.status_code in (200, 303)
    no_reason = post_form(
        client,
        base,
        f"{base}/lines/remove",
        {
            **form(version=version_of(engine, order_id), product_id=str(world["product"])),
            "reason": "",
        },
    )
    assert no_reason.status_code == 422
    removed = post_form(
        client,
        base,
        f"{base}/lines/remove",
        form(version=version_of(engine, order_id), product_id=str(world["product"])),
    )
    assert removed.status_code in (200, 303)
    with Session(engine) as db:
        history = orders.history(db, order_id)
        assert [(v.action, v.created_by_login) for v in history[:2]] == [
            ("edit", "planner"),
            ("edit", "planner"),
        ]
        assert all(v.reason == "Review fix check" for v in history[:2])
        assert orders.get(db, order_id).state.lines == ()  # type: ignore[union-attr]


def test_a_form_of_an_older_version_is_refused(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int, world: dict[str, int]
) -> None:
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    base = page(client, order_id)
    seen = version_of(engine, order_id)
    data = form(version=seen, product_id=str(world["product"]), quantity="144")
    assert post_form(client, base, f"{base}/lines", data).status_code in (200, 303)
    again = post_form(
        client,
        base,
        f"{base}/lines",
        {**form(version=seen, product_id=str(world["product"]), quantity="96")},
    )
    assert again.status_code == 422 and "обновите страницу" in again.text


def test_o09_approving_needs_the_right_and_is_journalled_when_refused(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int
) -> None:
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    base = page(client, order_id)
    answer = post_form(client, base, f"{base}/approve", form(version=version_of(engine, order_id)))
    assert answer.status_code == 403
    with Session(engine) as db:
        denied = db.scalars(select(AuditLog).where(AuditLog.action == "auth.access_denied")).all()
        assert any(e.details.get("permission") == "supply_planner.approve" for e in denied)
        assert orders.get(db, order_id).state.status == domain.DRAFT  # type: ignore[union-attr]


def test_o10_a_blocked_order_lists_its_reasons_and_stays_a_draft(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int
) -> None:
    """The run's result uses rules nobody chose (assumptions): approval answers 422 with the
    reasons listed; the draft and its lines stay visible."""
    sign_in(client, make_person(engine, app, "boss", ("supply_planner.approver",)))
    base = page(client, order_id)
    answer = post_form(client, base, f"{base}/approve", form(version=version_of(engine, order_id)))
    assert answer.status_code == 422
    assert "Утверждение невозможно" in answer.text and "правило-допущение" in answer.text
    with Session(engine) as db:
        assert orders.get(db, order_id).state.status == domain.DRAFT  # type: ignore[union-attr]


def test_reasons_every_blocked_line_shares_are_shown_once(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    order_id: int,
) -> None:
    """Owner, UAT of Gate 5: 41 lines repeated the same assumptions. A second product, with no
    stock and no package, joins the draft: the assumptions both lines use are listed once, with
    the way to the business rules; a line keeps only its own reasons; the long list does not
    float over the page."""
    with Session(engine) as db:
        second = Product(
            source_system="erply",
            external_id=2,
            name="Heater 2",
            code="SKU-2",
            brand_external_id=18,
        )
        db.add(second)
        db.commit()
        second_id = second.id
    planning_run.run_all(factory, "test", NOW)
    with Session(engine) as db:
        order = orders.get(db, order_id)
        result = planning_run.current_result(db, second_id, world["main"])
        assert order is not None and result is not None
        line = domain.Line(second_id, D(24), D(24), D(24), result_id=result.id)
        state = replace(order.state, lines=(*order.state.lines, line))
        orders.save(db, ACTOR, order_id, state, "edit", "second line")
        db.commit()
    sign_in(client, make_person(engine, app, "boss", ("supply_planner.approver",)))
    base = page(client, order_id)
    answer = post_form(client, base, f"{base}/approve", form(version=version_of(engine, order_id)))
    assert answer.status_code == 422
    text = answer.text
    assert "Заблокировано строк: 2 из 2." in text
    assert "У всех заблокированных строк (2):" in text
    assert 'href="/supply-planner/admin/rules"' in text
    assert "data-no-float" in text
    # Once in the refusal, once above the lines — not on each line (it was 2 + 2).
    assert text.count("правило-допущение (Типы документов спроса)") == 2
    assert "SKU-2: " in text and "нет объёма или массы упаковки" in text


def test_o06_the_eta_of_an_approved_order_moves_with_history_and_recalculates(
    engine: Engine, order_id: int, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """Approved (directly in the service, the rules aside), then the ETA moved from 23 April to
    7 May through the screen: a version "eta" and the pair recalculated at once — its incoming
    "order" now on 7 May (T19, T20)."""
    with Session(engine) as db:
        order = orders.get(db, order_id)
        assert order is not None
        approved = domain.State(
            domain.APPROVED,
            order.state.container_type,
            order.state.route,
            order.state.eta,
            order.state.lines,
            order.state.containers,
        )
        orders.save(db, ACTOR, order_id, approved, "approve", "x")
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    base = page(client, order_id)
    answer = post_form(
        client, base, f"{base}/eta", form(version=version_of(engine, order_id), eta="2027-05-07")
    )
    assert answer.status_code in (200, 303)
    with Session(engine) as db:
        assert [v.eta for v in orders.history(db, order_id)[:2]] == [
            date(2027, 5, 7),
            date(2027, 4, 23),
        ]
        current = planning_run.current_result(db, world["product"], world["main"])
        assert current is not None
        assert [(i["source"], i["eta"]) for i in current.result["incoming"]] == [
            ("order", "2027-05-07")
        ]


def test_o07_a_line_is_linked_to_a_po_line_of_its_product_and_warehouse_once(
    engine: Engine, order_id: int, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """Approved, then linked to PO 500/1 (SKU-1, Main): saved. A PO line of another warehouse —
    422; the same PO line for a second order — 422 (one receipt never stands for two lines)."""
    with Session(engine) as db:
        for document, warehouse in ((500, 1), (501, 9)):
            db.add(
                PurchaseLine(
                    document_id=document,
                    stable_row_id=1,
                    doc_type="PRCORDER",
                    status="PENDING",
                    doc_date=date(2027, 3, 1),
                    warehouse_external_id=warehouse,
                    product_external_id=1,
                    amount=D(120),
                    delivery_date=date(2027, 4, 23),
                )
            )
        order = orders.get(db, order_id)
        assert order is not None
        approved = domain.State(
            domain.APPROVED,
            order.state.container_type,
            order.state.route,
            order.state.eta,
            order.state.lines,
            order.state.containers,
        )
        orders.save(db, ACTOR, order_id, approved, "approve", "x")
        other = orders.create(
            db,
            ACTOR,
            order.factory_id,
            order.warehouse_id,
            date(2027, 3, 15),
            domain.State(domain.DRAFT, None, None, None, (domain.Line(world["product"], D(24)),)),
            "x",
        )
        orders.save(
            db,
            ACTOR,
            other,
            domain.State(
                domain.APPROVED, None, None, None, (domain.Line(world["product"], D(24)),)
            ),
            "approve",
            "x",
        )
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    base = page(client, order_id)
    product = str(world["product"])
    wrong = post_form(
        client,
        base,
        f"{base}/po-link",
        form(
            version=version_of(engine, order_id),
            product_id=product,
            document_id="501",
            stable_row_id="1",
        ),
    )
    assert wrong.status_code == 422
    linked = post_form(
        client,
        base,
        f"{base}/po-link",
        form(
            version=version_of(engine, order_id),
            product_id=product,
            document_id="500",
            stable_row_id="1",
        ),
    )
    assert linked.status_code in (200, 303)
    second = page(client, other)
    taken = post_form(
        client,
        second,
        f"{second}/po-link",
        form(
            version=version_of(engine, other),
            product_id=product,
            document_id="500",
            stable_row_id="1",
        ),
    )
    assert taken.status_code == 422
    with Session(engine) as db:
        assert orders.get(db, order_id).state.lines[0].po_line == (500, 1)  # type: ignore[union-attr]


def test_o04_add_a_line_by_its_code(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int, world: dict[str, int]
) -> None:
    """SKU-3 of the same factory added with 120: a version by "planner" with the line; an unknown
    code — 422, nothing added (review WP7: Add was not covered)."""
    from app.catalog.models import Product

    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        third = Product(
            source_system="erply", external_id=3, name="P3", code="SKU-3", brand_external_id=18
        )
        db.add(third)
        db.flush()
        sku.save(
            db,
            ACTOR,
            third.id,
            sku.SkuValues(plant.factory_id, None, None, D("0.5"), D(5), None, None, "active"),
            MANUAL,
            "x",
        )
        added_id = third.id
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    base = page(client, order_id)
    unknown = post_form(
        client,
        base,
        f"{base}/lines/add",
        form(version=version_of(engine, order_id), code="NOPE", quantity="24"),
    )
    assert unknown.status_code == 422
    added = post_form(
        client,
        base,
        f"{base}/lines/add",
        form(version=version_of(engine, order_id), code="SKU-3", quantity="120"),
    )
    assert added.status_code in (200, 303)
    with Session(engine) as db:
        order = orders.get(db, order_id)
        assert order is not None
        assert [(x.product, x.quantity) for x in order.state.lines] == [
            (world["product"], D(120)),
            (added_id, D(120)),
        ]
        newest = orders.history(db, order_id)[0]
        assert (newest.action, newest.created_by_login, newest.reason) == (
            "edit",
            "planner",
            "Review fix check",
        )
        entry = db.scalars(
            select(AuditLog)
            .where(AuditLog.action == "supply_planner.order_saved")
            .order_by(AuditLog.id.desc())
        ).first()
        assert entry is not None and entry.actor_login == "planner"
        assert (entry.details["action"], entry.details["lines"], entry.details["reason"]) == (
            "edit",
            2,
            "Review fix check",
        )


def test_the_list_comes_a_page_at_a_time(
    engine: Engine, app: FastAPI, client: TestClient, order_id: int, world: dict[str, int]
) -> None:
    """101 orders: the first page shows 100 and the way on, the second the last one (review WP7:
    the whole list was read at once)."""
    with Session(engine) as db:
        (plant,) = logistics.current_factories(db)
        state = domain.State(
            domain.DRAFT, None, None, None, (domain.Line(world["product"], D(24)),)
        )
        for week in range(100):
            orders.create(
                db,
                ACTOR,
                plant.factory_id,
                world["main"],
                date(2027, 3, 15) + timedelta(weeks=week),
                state,
                "x",
            )
        db.commit()
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    first = client.get(LIST).text
    assert first.count('href="/supply-planner/orders/') == 100 and "?page=2" in first
    second = client.get(f"{LIST}?page=2").text
    assert second.count('href="/supply-planner/orders/') == 1


def test_an_empty_build_says_why_and_where_to_look(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    """Owner, UAT of Gate 5: "drafts created: 0" said nothing more. Without a recommendation to
    order the page says so, counts the pairs calculated incompletely and links the data
    quality screen."""
    sign_in(client, make_person(engine, app, "buyer", ("supply_planner.editor",)))
    built = post_form(
        client,
        "/supply-planner/orders",
        "/supply-planner/orders/build",
        {"reason": "UAT", "submission": secrets.token_urlsafe(16)},
    )
    assert built.status_code == 200
    assert "Создано черновиков: 0" in built.text
    assert "Рекомендаций к заказу нет" in built.text
    assert "Посчитать полностью не удалось для 0 пар" in built.text
    assert 'href="/supply-planner/data-quality"' in built.text


def test_the_module_screens_are_its_side_menu(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    """Owner, UAT of Gate 5: the main sections on top, the module's own screens on the left; the
    screen open (an order's page too) is marked, and so is the module on top."""
    sign_in(client, make_person(engine, app, "buyer", ("supply_planner.editor",)))
    page = client.get("/supply-planner/orders").text
    header = page[page.index("<header") : page.index("</header>")]
    assert 'active" href="/supply-planner/" aria-current="page"' in header
    side = page[page.index('<nav class="card side-menu"') :]
    side = side[: side.index("</nav>")]
    for path in ("/supply-planner/", "/supply-planner/data-quality", "/supply-planner/plans"):
        assert f'href="{path}"' in side
    assert 'active" href="/supply-planner/orders" aria-current="page"' in side
    assert 'active" href="/supply-planner/" aria-current' not in side
    assert "/supply-planner/admin/rules" not in side  # the module administrator's only


def side_menu_of(page: str) -> str:
    side = page[page.index('<nav class="card side-menu"') :]
    return side[: side.index("</nav>")]


def test_working_screens_in_the_module_settings_in_the_settings(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    """Owner, UAT of Gate 5: the data quality screen showed the settings' side menu; the
    module's settings are in the settings only, its working screens in the module only."""
    sign_in(
        client,
        make_person(engine, app, "sp_admin", ("supply_planner.admin", "supply_planner.editor")),
    )
    quality = side_menu_of(client.get("/supply-planner/data-quality").text)
    assert 'active" href="/supply-planner/data-quality" aria-current="page"' in quality
    assert "/admin/settings" not in quality and "/supply-planner/admin/rules" not in quality
    rules = side_menu_of(client.get("/supply-planner/admin/rules").text)
    assert 'active" href="/admin/settings/supply_planner" aria-current="page"' in rules
    section = client.get("/admin/settings/supply_planner").text
    assert 'href="/supply-planner/admin/rules"' in section
    assert 'href="/supply-planner/data-quality"' not in section
