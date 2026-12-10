"""Freight rates, the holding rate and exchange rates of WP6 slice 3 (SUP-17, SUP-18, SP14, T23,
D-51, D-68): periods without overlap, amounts never in the journal, financial permissions, and
the stored rates feeding freight per unit. Synthetic data; expected values by hand."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.catalog.models import Warehouse
from app.core import settings_store
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.origin import Origin
from app.modules.supply_planner.domain.freight import freight_per_unit
from app.modules.supply_planner.models import RecalcRequest
from app.modules.supply_planner.services import logistics, rates, recalc, reference
from tests.integration.conftest import make_person, other_client, post_form, sign_in

pytestmark = pytest.mark.db

ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
PAGE = "/supply-planner/admin/rates"


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    with Session(engine) as db:
        main = Warehouse(source_system="erply", external_id=1, name="Main")
        db.add(main)
        db.flush()
        _, maker = reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker", True, (), ()), MANUAL, "x"
        )
        _, forty = reference.save_container_type(
            db,
            ACTOR,
            None,
            reference.ContainerValues("40HC", Decimal(67), Decimal(26000), None, True),
            MANUAL,
            "x",
        )
        _, a = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("A", None, True), MANUAL, "x"
        )
        _, b = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("B", None, True), MANUAL, "x"
        )
        assert maker and forty and a and b
        _, plant = logistics.save_factory(
            db, ACTOR, None, logistics.FactoryValues(maker, "Plant", None, None, True), MANUAL, "x"
        )
        assert plant
        _, route = logistics.save_route(
            db,
            ACTOR,
            None,
            logistics.RouteValues(plant, a, b, main.id, "Sea", True, True, (1,) * 7),
            MANUAL,
            "x",
        )
        assert route
        db.execute(delete(RecalcRequest))
        ids = {"route": route, "forty": forty, "plant": plant, "main": main.id}
        db.commit()
    return ids


def rate(
    world: dict[str, int], start: date, end: date | None, amount: str, **kw: Any
) -> rates.RateValues:
    values: dict[str, Any] = {
        "route_id": world["route"],
        "container_type_id": world["forty"],
        "period_start": start,
        "period_end": end,
        "amount": Decimal(amount),
        "currency": "EUR",
        "includes": "port fees",
        "active": True,
    }
    values.update(kw)
    return rates.RateValues(**values)


def test_stored_rates_give_freight_per_unit_by_period(
    engine: Engine, world: dict[str, int]
) -> None:
    """SP14 and T23 on stored rates: 3 000 x 0.134 / 67 = 6.00 EUR; from April 3 600 -> 7.20."""
    with Session(engine) as db:
        rates.save_rate(
            db, ACTOR, None, rate(world, date(2027, 1, 1), date(2027, 3, 31), "3000"), MANUAL, "q1"
        )
        rates.save_rate(db, ACTOR, None, rate(world, date(2027, 4, 1), None, "3600"), MANUAL, "q2")
        db.commit()
        stored = rates.domain_rates(db)
        container = reference.current_container_types(db)[0].volume_m3
        pending = [r.scope for r in recalc.pending(db)]
    feb = freight_per_unit(
        stored, world["route"], world["forty"], date(2027, 2, 1), Decimal("0.134"), container
    )
    may = freight_per_unit(
        stored, world["route"], world["forty"], date(2027, 5, 1), Decimal("0.134"), container
    )
    assert (feb.amount, may.amount) == (Decimal("6.00"), Decimal("7.20"))
    assert pending == [{"all": False, "factories": [], "pairs": [[world["plant"], world["main"]]]}]


def test_overlapping_periods_are_refused_inactive_ones_are_not(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        rates.save_rate(
            db, ACTOR, None, rate(world, date(2027, 1, 1), date(2027, 3, 31), "3000"), MANUAL, "x"
        )
        with pytest.raises(rates.InvalidValue, match="overlap"):
            rates.save_rate(
                db, ACTOR, None, rate(world, date(2027, 3, 31), None, "3600"), MANUAL, "x"
            )
        assert (
            rates.save_rate(
                db,
                ACTOR,
                None,
                rate(world, date(2027, 3, 1), None, "3600", active=False),
                MANUAL,
                "x",
            )
            == "saved"
        )
        for wrong, name in (
            (rate(world, date(2028, 1, 1), date(2027, 1, 1), "1"), "period"),
            (rate(world, date(2028, 1, 1), None, "0"), "amount"),
            (rate(world, date(2028, 1, 1), None, "1", currency="eur"), "currency"),
            (rate(world, date(2028, 1, 1), None, "1", route_id=424242), "route"),
            (rate(world, date(2028, 1, 1), None, "1", container_type_id=424242), "container_type"),
        ):
            with pytest.raises(rates.InvalidValue, match=name):
                rates.save_rate(db, ACTOR, None, wrong, MANUAL, "x")


def test_amounts_never_reach_the_journal(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        rates.save_rate(
            db, ACTOR, None, rate(world, date(2027, 1, 1), None, "3123.45"), MANUAL, "x"
        )
        rates.save_holding_rate(db, ACTOR, Decimal("8.75"), MANUAL, "capital cost")
        rates.save_exchange_rate(db, ACTOR, "CNY", Decimal("0.1298"), MANUAL, "bank")
        db.commit()
        entries = db.scalars(
            select(AuditLog).where(AuditLog.action.like("supply_planner.%_rate_saved"))
        ).all()
        holding = rates.holding_rate(db)
        exchange = rates.exchange_rates(db)
    assert len(entries) == 3
    for value in ("3123", "8.75", "0.1298"):
        assert all(value not in str(e.details) for e in entries)
    assert holding is not None and holding.percent_a_year == Decimal("8.75")
    assert exchange["CNY"].eur_per_unit == Decimal("0.1298")
    with Session(engine) as db:
        with pytest.raises(rates.InvalidValue, match="currency"):
            rates.save_exchange_rate(db, ACTOR, "EUR", Decimal(1), MANUAL, "x")
        with pytest.raises(rates.InvalidValue, match="percent"):
            rates.save_holding_rate(db, ACTOR, Decimal(101), MANUAL, "x")


def test_the_screen_needs_financials_and_the_administrator(
    engine: Engine, world: dict[str, int], app: FastAPI, client: TestClient
) -> None:
    sign_in(client, make_person(engine, app, "admin_only", ("supply_planner.admin",)))
    assert client.get(PAGE).status_code == 403
    finance = other_client(app)
    sign_in(finance, make_person(engine, app, "finance", ("supply_planner.financials",)))
    assert finance.get(PAGE).status_code == 403
    buyer = other_client(app)
    sign_in(
        buyer,
        make_person(engine, app, "buyer", ("supply_planner.admin", "supply_planner.financials")),
    )
    assert buyer.get(PAGE).status_code == 200
    form = {
        "freight_rate_id": "0",
        "route_id": str(world["route"]),
        "container_type_id": str(world["forty"]),
        "period_start": "2027-01-01",
        "period_end": "",
        "amount": "3000,50",
        "currency": "eur",
        "active": "true",
        "origin": "manual",
        "reason": "Forwarder offer",
    }
    response = post_form(buyer, PAGE, f"{PAGE}/freight", form)
    assert [r.status_code for r in response.history] == [303]
    assert "3000.5 EUR" in response.text
    # UAT (Gate 5, slice 9): the form's reason field is empty again after saving; the stamp of
    # the current version shows the reason it was saved with.
    assert "Причина: Forwarder offer" in response.text
    holding = post_form(
        buyer,
        PAGE,
        f"{PAGE}/holding",
        {"percent_a_year": "8", "origin": "manual", "reason": "assumed"},
    )
    assert "допущение, не подтверждено KTS (Q-36)" in holding.text
    refused = post_form(
        finance, "/", f"{PAGE}/holding", {"percent_a_year": "9", "origin": "manual", "reason": "x"}
    )
    assert refused.status_code == 403
    with Session(engine) as db:
        assert [r.amount for r in rates.current_rates(db)] == [Decimal("3000.50")]
        current = rates.holding_rate(db)
    assert current is not None and current.percent_a_year == Decimal(8)


def test_without_routes_or_containers_the_screen_links_where_to_set_them_up(
    engine: Engine, app: FastAPI, client: TestClient
) -> None:
    """Owner, UAT of Gate 5: "a rate needs a route and a container type" named what is missing,
    but not where to set it up."""
    sign_in(
        client,
        make_person(engine, app, "buyer", ("supply_planner.admin", "supply_planner.financials")),
    )
    page = client.get(PAGE).text
    assert "Для ставки нужны маршрут и тип контейнера." in page
    assert 'href="/supply-planner/admin/reference"' in page
    assert 'href="/supply-planner/admin/logistics"' in page


def test_the_default_container_type_is_chosen_by_name(
    engine: Engine, world: dict[str, int], app: FastAPI, client: TestClient
) -> None:
    """Owner, UAT of Gate 5: the setting asked for a container type's number, which no screen
    showed. It offers the active container types by name; another number is refused."""
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    section = "/admin/settings/supply_planner"
    page = client.get(section).text
    # The screens of the section first, then its settings, each part under its heading (owner,
    # UAT of Gate 5: "the fourth card" was counted from the top of the screens' list).
    screens, values = page.index("Экраны раздела"), page.index("Настройки раздела")
    assert screens < page.index('href="/supply-planner/admin/rates"') < values
    assert values < page.index('action="/admin/settings/supply_planner.default_container_type"')
    form = page[page.index('action="/admin/settings/supply_planner.default_container_type"') :]
    form = form[: form.index("</form>")]
    assert '<option value="0" selected>не задано</option>' in form
    assert f'<option value="{world["forty"]}">40HC</option>' in form
    action = "/admin/settings/supply_planner.default_container_type"
    wrong = post_form(client, section, action, {"value": str(world["forty"] + 999)})
    assert wrong.status_code == 422
    chosen = post_form(client, section, action, {"value": str(world["forty"]), "comment": "40HC"})
    assert chosen.status_code == 200
    assert f'<option value="{world["forty"]}" selected>40HC</option>' in chosen.text
    with Session(engine) as db:
        assert settings_store.current(db, "supply_planner.default_container_type") == world["forty"]
