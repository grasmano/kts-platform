"""Variants of a draft compared (WP7 slice 8; ORD-09, D-68, O12, T23, T24).

Synthetic: container "A" 60 m³ / 20 000 kg (3 000 EUR on the default route "Sea", 5 000 on the
other route "Air"), container "B" 30 m³ / 20 000 kg (2 000 EUR on "Sea"); SKU-1 and SKU-2 at
0.5 m³, 5 kg, 100 EUR a unit, factory multiple 24; holding 5.2 % a year. The draft of the week of
8 March: 72 of SKU-1 (36 m³ — 60 % of A), ETA Fri 23 April. The next week's draft: 96 of SKU-2.
SKU-1's current result (run of 1 March): opening 200, forecast 10 a week for 12 weeks, nothing
else, both shortfall rules "lost". Every expected value is worked out in the docstrings."""

import secrets
import threading
import time
from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.catalog.models import Product
from app.core.audit.models import AuditLog
from app.modules.supply_planner.domain import orders as domain
from app.modules.supply_planner.models import PlanningResult, PlanningRun
from app.modules.supply_planner.services import (
    logistics,
    orders,
    rates,
    reference,
    sku,
    variants,
)
from tests.integration.conftest import make_person, post_form, sign_in
from tests.integration.test_supply_planner_run import ACTOR, MANUAL, NOW, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]

D = Decimal
FIRST = date(2027, 3, 1)


def setup(db: Session, world: dict[str, int]) -> tuple[int, int, dict[str, int]]:
    (plant,) = logistics.current_factories(db)
    (sea,) = logistics.current_routes(db)
    (port_a, port_b) = [p.port_id for p in logistics.current_ports(db)]
    logistics.save_route(
        db,
        ACTOR,
        None,
        logistics.RouteValues(
            plant.factory_id,
            port_a,
            port_b,
            world["main"],
            "Air",
            False,
            True,
            (0, 10, 0, 5, 0, 0, 0),
        ),
        MANUAL,
        "x",
    )
    air = next(r.route_id for r in logistics.current_routes(db) if r.name == "Air")
    second = Product(
        source_system="erply", external_id=2, name="P2", code="SKU-2", brand_external_id=18
    )
    db.add(second)
    db.flush()
    for product in (world["product"], second.id):
        sku.save(
            db,
            ACTOR,
            product,
            sku.SkuValues(plant.factory_id, None, None, D("0.5"), D(5), None, None, "active"),
            MANUAL,
            "x",
        )
        sku.save_price(db, ACTOR, product, D(100), "EUR", MANUAL, "x")
    ids: dict[str, int] = {"sea": sea.route_id, "air": air, "sku2": second.id}
    for name, volume in (("A", 60), ("B", 30)):
        _, made = reference.save_container_type(
            db,
            ACTOR,
            None,
            reference.ContainerValues(name, D(volume), D(20000), None, True),
            MANUAL,
            "x",
        )
        assert made
        ids[name] = made
    for route, container, amount in (
        (sea.route_id, ids["A"], 3000),
        (sea.route_id, ids["B"], 2000),
        (air, ids["A"], 5000),
    ):
        rates.save_rate(
            db,
            ACTOR,
            None,
            rates.RateValues(
                route, container, date(2027, 1, 1), None, D(amount), "EUR", None, True
            ),
            MANUAL,
            "x",
        )
    rates.save_holding_rate(db, ACTOR, D("5.2"), MANUAL, "x")
    run = PlanningRun(
        trigger="test",
        as_of=FIRST,
        first_week=FIRST,
        algorithm="wp6-4",
        started_at=NOW,
        finished_at=NOW,
        status="done",
        stale=False,
        settings={},
        rules={},
        pairs=1,
    )
    db.add(run)
    db.flush()
    weeks = [
        {"week": "x", "forecast": "10", "need": "0", "receipt": "0", "reserve": "0"}
        for _ in range(12)
    ]
    db.add(
        PlanningResult(
            run_id=run.id,
            product_id=world["product"],
            warehouse_id=world["main"],
            inputs={"first_week": FIRST.isoformat(), "rule_need": "lost", "rule_forecast": "lost"},
            inputs_hash="",
            result={"opening": "200", "weeks": weeks, "rules_used": []},
            result_hash="",
            deadline=date(2027, 3, 10),
            quantity=D(72),
            flags=[],
            changes=[],
        )
    )
    draft = orders.create(
        db,
        ACTOR,
        plant.factory_id,
        world["main"],
        date(2027, 3, 8),
        domain.State(
            domain.DRAFT,
            ids["A"],
            sea.route_id,
            date(2027, 4, 23),
            (domain.Line(world["product"], D(72), D(70), D(72)),),
            1,
        ),
        "x",
    )
    following = orders.create(
        db,
        ACTOR,
        plant.factory_id,
        world["main"],
        date(2027, 3, 15),
        domain.State(
            domain.DRAFT,
            ids["A"],
            sea.route_id,
            date(2027, 4, 30),
            (domain.Line(second.id, D(96)),),
            1,
        ),
        "x",
    )
    return draft, following, ids


def test_o12_the_variants_side_by_side(engine: Engine, world: dict[str, int]) -> None:
    """- recommended: 1 container A, 60 % full; 3 000 EUR, 3 000 / 72 per unit; shipment day
      23 April - 30 days at sea = 24 March. SKU-1 arrives in the week that holds Fri 23 April —
      the week of 19 April, week 7 (the rule of every receipt, review WP7): J_7 = 200 - 8 x 10 +
      72 = 192, all surplus; excess over weeks 7…11: 192 + 182 + 172 + 162 + 152 = 860 units x
      100 = 86 000 EUR-weeks, peak 19 200, holding 86 000 x 5.2 % / 52 = 86 EUR;
    - top up: 24 m³ free take 48 of SKU-2 (2 x 24): 120 units, 60 m³ — 100 %; 3 000 / 120 = 25;
      SKU-2 has no result: the money totals are unknown, not SKU-1's alone;
    - postpone: the same 72, ETA 30 April — week of 26 April, week 8: J_8 = 200 - 9 x 10 + 72 =
      182; excess 182 + 172 + 162 + 152 = 668 units — 66 800 EUR-weeks;
    - container B (30 m³): 48 + 24 units in 2 containers; 2 x 2 000 = 4 000 EUR;
    - route Air: ordered on Wed 10 March (the latest day the Sea route brings it by 23 April),
      10 working days → Wed 24 March, + 5 days = Mon 29 March, week 4; 5 000 EUR.
    No variant is chosen: they are only listed."""
    with Session(engine) as db:
        draft, _following, ids = setup(db, world)
        order = orders.get(db, draft)
        assert order is not None
        found = {(v.kind, v.param): v for v in variants.variants(db, order)}
    assert set(found) == {
        ("recommended", None),
        ("top_up", None),
        ("postpone", None),
        ("container", ids["B"]),
        ("route", ids["air"]),
    }
    rec = found[("recommended", None)]
    assert rec.layout is not None and [c.volume_pct for c in rec.layout.containers] == [D(60)]
    assert rec.cost.shipment_day == date(2027, 3, 24)
    assert rec.cost.freight.total == D(3000) and rec.per_unit == D(3000) / D(72)
    (line,) = rec.lines
    assert line.metrics is not None and line.metrics.arrival_week == 7
    assert (line.metrics.surplus, line.metrics.capital_weeks, line.metrics.peak_capital) == (
        D(192),
        D(86000),
        D(19200),
    )
    assert line.metrics.holding_cost == D(86)
    top = found[("top_up", None)]
    assert top.taken == {ids["sku2"]: D(48)}
    assert [c.volume_pct for c in top.layout.containers] == [D(100)]  # type: ignore[union-attr]
    assert top.per_unit == D(25)
    assert top.totals.capital_weeks is None and top.totals.holding_cost is None
    later = found[("postpone", None)]
    assert later.state.eta == date(2027, 4, 30)
    assert later.lines[0].quantity == D(72)
    assert later.lines[0].metrics.arrival_week == 8  # type: ignore[union-attr]
    assert later.lines[0].metrics.capital_weeks == D(66800)  # type: ignore[union-attr]
    small = found[("container", ids["B"])]
    assert small.state.containers == 2 and small.cost.freight.total == D(4000)
    air = found[("route", ids["air"])]
    assert air.state.eta == date(2027, 3, 29) and air.cost.freight.total == D(5000)
    assert air.lines[0].metrics.arrival_week == 4  # type: ignore[union-attr]


def test_o12_applying_a_variant_is_a_new_version_journalled(
    engine: Engine, world: dict[str, int]
) -> None:
    """Top up applied: the draft orders 72 of SKU-1 and 48 of SKU-2 (a version "variant"), the
    next draft keeps 48 of SKU-2; both journalled with the variant."""
    with Session(engine) as db:
        draft, following, ids = setup(db, world)
        assert variants.apply(db, ACTOR, draft, "top_up", None, "fill the container") == "saved"
        after, rest = orders.get(db, draft), orders.get(db, following)
        assert after is not None and rest is not None
        assert {(x.product, x.quantity) for x in after.state.lines} == {
            (world["product"], D(72)),
            (ids["sku2"], D(48)),
        }
        assert after.version.action == "variant" and after.state.status == domain.DRAFT
        assert [(x.product, x.quantity) for x in rest.state.lines] == [(ids["sku2"], D(48))]
        logged = [
            e.details.get("variant")
            for e in db.scalars(
                select(AuditLog).where(AuditLog.action == "supply_planner.order_saved")
            ).all()
        ]
        assert logged.count("top_up") == 2
        with pytest.raises(orders.InvalidValue, match="variant"):
            variants.apply(db, ACTOR, draft, "container", 999, "x")


def test_the_comparison_screen_shows_money_only_with_financials_and_applies(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """A viewer sees the five variants without freight or capital; a buyer with financials sees
    3 000 EUR; a planner applies "postpone" through the form — a new version with ETA 30 April.
    An approved order has no comparison (404)."""
    with Session(engine) as db:
        draft, following, _ids = setup(db, world)
        db.commit()
    path = f"/supply-planner/orders/{draft}/variants"
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    plain = client.get(path)
    assert plain.status_code == 200 and "отложить на следующее окно" in plain.text
    assert "3000 EUR" not in plain.text and "Хранение" not in plain.text
    assert "нед. покрытия" in plain.text  # surplus in weeks of cover, line by line
    sign_in(
        client,
        make_person(engine, app, "planner", ("supply_planner.editor", "supply_planner.financials")),
    )
    with_money = client.get(path).text
    assert "3000 EUR" in with_money
    assert "Хранение, EUR (ручная настройка)" in with_money  # the class of the rate itself
    with Session(engine) as db:
        version = str(orders.get(db, draft).version.id)  # type: ignore[union-attr]
    applied = post_form(
        client,
        path,
        f"/supply-planner/orders/{draft}/variants/apply",
        {
            "reason": "later is cheaper",
            "submission": secrets.token_urlsafe(24),
            "version": version,
            "kind": "postpone",
            "param": "0",
        },
    )
    assert applied.status_code in (200, 303)
    with Session(engine) as db:
        after = orders.get(db, draft)
        assert after is not None and after.state.eta == date(2027, 4, 30)
        assert after.version.action == "variant"
        approved = orders.get(db, following)
        assert approved is not None
        orders.save(
            db,
            ACTOR,
            following,
            domain.State(
                domain.APPROVED,
                approved.state.container_type,
                approved.state.route,
                approved.state.eta,
                approved.state.lines,
                approved.state.containers,
            ),
            "approve",
            "x",
        )
        db.commit()
    assert client.get(f"/supply-planner/orders/{following}/variants").status_code == 404


def test_topping_up_waits_for_an_edit_of_the_next_draft_and_takes_what_is_left(
    engine: Engine, world: dict[str, int]
) -> None:
    """A planner cuts the next draft from 96 to 24 of SKU-2 and holds the transaction; another
    applies "top up". It waits for the lock of both drafts, then takes the 24 there are — not the
    48 read before (review WP7) — and the emptied next draft is cancelled."""
    with Session(engine) as db:
        draft, following, ids = setup(db, world)
        db.commit()
    holder = Session(engine)
    donor = orders.get(holder, following)
    assert donor is not None
    cut = (replace(donor.state.lines[0], quantity=D(24)),)
    assert (
        orders.save(holder, ACTOR, following, replace(donor.state, lines=cut), "edit", "x")
        == "saved"
    )
    outcome: list[object] = []

    def apply() -> None:
        with Session(engine) as db:
            outcome.append(variants.apply(db, ACTOR, draft, "top_up", None, "fill"))
            db.commit()

    worker = threading.Thread(target=apply)
    worker.start()
    time.sleep(0.5)
    assert worker.is_alive()  # waiting for the lock of the drafts
    holder.commit()
    holder.close()
    worker.join(20)
    assert outcome == ["saved"]
    with Session(engine) as db:
        after, rest = orders.get(db, draft), orders.get(db, following)
        assert after is not None and rest is not None
        assert dict((x.product, x.quantity) for x in after.state.lines)[ids["sku2"]] == D(24)
        assert rest.state.status == domain.CANCELLED


def test_variants_keep_the_draft_quantities_and_top_up_moves_exactly_what_it_takes(
    engine: Engine, world: dict[str, int]
) -> None:
    """The draft orders 96 of SKU-1 though 72 were recommended. "As recommended" shows 72;
    "postpone" keeps 96 (it showed 72). Top up: 96 x 0.5 = 48 m³, 12 m³ free take 24 of SKU-2;
    applied, the two drafts together still hold 96 + 96 of SKU-2 + SKU-1's 96 — nothing lost or
    made: 96 of SKU-1, 24 + 72 of SKU-2 (review WP7 verify)."""
    with Session(engine) as db:
        draft, following, ids = setup(db, world)
        order = orders.get(db, draft)
        assert order is not None
        more = (replace(order.state.lines[0], quantity=D(96)),)
        orders.save(db, ACTOR, draft, replace(order.state, lines=more), "edit", "x")
        order = orders.get(db, draft)
        assert order is not None
        found = {(v.kind, v.param): v for v in variants.variants(db, order)}
        assert found[("recommended", None)].state.lines[0].quantity == D(72)
        assert found[("postpone", None)].state.lines[0].quantity == D(96)
        assert found[("top_up", None)].taken == {ids["sku2"]: D(24)}
        variants.apply(db, ACTOR, draft, "top_up", None, "fill")
        after, rest = orders.get(db, draft), orders.get(db, following)
        assert after is not None and rest is not None
        assert {(x.product, x.quantity) for x in after.state.lines} == {
            (world["product"], D(96)),
            (ids["sku2"], D(24)),
        }
        assert [(x.product, x.quantity) for x in rest.state.lines] == [(ids["sku2"], D(72))]


def test_a_variant_with_overflow_shares_freight_over_what_is_laid(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    """The draft orders 144 of SKU-1 in one container A (60 m³): 120 laid, 24 overflow.
    "Postpone" keeps them: freight 3 000 EUR over the 120 laid — 25 a unit, not 3 000 / 144 —
    and the estimate is marked incomplete on the screen (review WP7 verify 2)."""
    with Session(engine) as db:
        draft, _following, _ids = setup(db, world)
        order = orders.get(db, draft)
        assert order is not None
        more = (replace(order.state.lines[0], quantity=D(144)),)
        orders.save(db, ACTOR, draft, replace(order.state, lines=more), "edit", "x")
        order = orders.get(db, draft)
        assert order is not None
        later = variants.build(db, order, "postpone", None)
        db.commit()
    assert later.cost.freight.total == D(3000) and later.per_unit == D(25)
    assert later.cost.incomplete == ("overflow",)
    sign_in(
        client,
        make_person(engine, app, "buyer", ("supply_planner.viewer", "supply_planner.financials")),
    )
    page = client.get(f"/supply-planner/orders/{draft}/variants").text
    assert "переполнение без перевозки" in page


def test_a_next_draft_that_appears_while_waiting_makes_top_up_stale(
    engine: Engine, world: dict[str, int]
) -> None:
    """No next draft when "top up" looks before locking; one appears while it waits: refused as
    stale — never taken from unlocked (review WP7 verify 2)."""
    from unittest import mock

    with Session(engine) as db:
        draft, following, _ids = setup(db, world)
        order = orders.get(db, draft)
        assert order is not None
        appeared = variants._next_draft(db, order)
        with (
            mock.patch.object(variants, "_next_draft", side_effect=[None, appeared, appeared]),
            pytest.raises(orders.InvalidValue, match="stale"),
        ):
            variants.apply(db, ACTOR, draft, "top_up", None, "fill")
        assert orders.get(db, following).state.lines[0].quantity == D(96)  # type: ignore[union-attr]


def test_a_next_draft_appearing_after_the_check_under_the_lock_is_not_used(
    engine: Engine, world: dict[str, int]
) -> None:
    """No next draft before the lock, none under the lock; one appears afterwards: "top up" has
    nothing to take ("no next draft"), nothing is saved — the unlocked draft is never used (the
    base saved both, review WP7 verify 3)."""
    from unittest import mock

    with Session(engine) as db:
        draft, following, _ids = setup(db, world)
        order = orders.get(db, draft)
        assert order is not None
        appeared = variants._next_draft(db, order)
        versions = len(orders.history(db, draft)), len(orders.history(db, following))
        with (
            mock.patch.object(variants, "_next_draft", side_effect=[None, None, appeared]),
            pytest.raises(orders.InvalidValue, match="no_next_draft"),
        ):
            variants.apply(db, ACTOR, draft, "top_up", None, "fill")
        assert (len(orders.history(db, draft)), len(orders.history(db, following))) == versions
