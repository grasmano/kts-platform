"""Factories, calendars, ports and routes of WP6 slice 1 (SUP-03, D-62, D-68): versions, the one
default route of a pair, the recalculation queue, validation and permissions. Synthetic data:
two manufacturers, none special in code (D-65)."""

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from app.catalog.models import Brand, Warehouse
from app.core.audit.journal import Actor
from app.core.audit.models import AuditLog
from app.core.origin import Origin
from app.modules.supply_planner.domain.calendar import arrival
from app.modules.supply_planner.models import (
    FactoryCalendarVersion,
    FactoryVersion,
    RecalcRequest,
    RouteVersion,
)
from app.modules.supply_planner.services import logistics, recalc, reference
from tests.integration.conftest import make_person, post_form, sign_in

pytestmark = pytest.mark.db

PAGE = "/supply-planner/admin/logistics"
ACTOR = Actor(user_id=None, login="test")
MANUAL = Origin("manual")
NO_STAGES: tuple[int | None, ...] = (None,) * 7


def journal(engine: Engine, action: str) -> list[AuditLog]:
    with Session(engine) as db:
        return list(db.scalars(select(AuditLog).where(AuditLog.action == action)).all())


@pytest.fixture
def world(engine: Engine) -> dict[str, int]:
    """Two manufacturers, two warehouses (one without Erply), two ports and one factory."""
    with Session(engine) as db:
        db.add(Brand(source_system="erply", external_id=18, name="Brand A"))
        main = Warehouse(source_system="erply", external_id=1, name="Main")
        local = Warehouse(source_system="manual", external_id=900001, name="Local 3PL")
        db.add_all([main, local])
        db.flush()
        _, maker = reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker One", True, (18,), ()), MANUAL, "x"
        )
        _, other = reference.save_manufacturer(
            db, ACTOR, None, reference.ManufacturerValues("Maker Two", True, (), ()), MANUAL, "x"
        )
        _, ningbo = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("Ningbo", "CNNGB", True), MANUAL, "x"
        )
        _, tallinn = logistics.save_port(
            db, ACTOR, None, logistics.PortValues("Muuga", "EEMUG", True), MANUAL, "x"
        )
        assert maker and other and ningbo and tallinn
        _, factory = logistics.save_factory(
            db,
            ACTOR,
            None,
            logistics.FactoryValues(maker, "Plant 1", Decimal(100), Decimal(24), True),
            MANUAL,
            "Set up",
        )
        assert factory
        ids = {
            "maker": maker,
            "other": other,
            "ningbo": ningbo,
            "muuga": tallinn,
            "factory": factory,
            "main": main.id,
            "local": local.id,
        }
        db.execute(delete(RecalcRequest))  # start each test with an empty queue
        db.commit()
    return ids


def route(world: dict[str, int], name: str, **values: Any) -> logistics.RouteValues:
    base: dict[str, Any] = {
        "factory_id": world["factory"],
        "port_from_id": world["ningbo"],
        "port_to_id": world["muuga"],
        "warehouse_id": world["main"],
        "name": name,
        "is_default": True,
        "active": True,
        "stages": (2, 30, 3, 35, 5, 2, 1),
    }
    base.update(values)
    return logistics.RouteValues(**base)


def queued(engine: Engine) -> list[dict[str, Any]]:
    with Session(engine) as db:
        return [r.scope for r in recalc.pending(db)]


def test_a_factory_change_is_a_version_and_queues_its_recalculation(
    engine: Engine, world: dict[str, int]
) -> None:
    values = logistics.FactoryValues(world["maker"], "Plant 1", Decimal(120), Decimal(24), True)
    with Session(engine) as db:
        outcome, _ = logistics.save_factory(db, ACTOR, world["factory"], values, MANUAL, "MOQ up")
        again, _ = logistics.save_factory(db, ACTOR, world["factory"], values, MANUAL, "again")
        db.commit()
        versions = db.scalars(select(FactoryVersion).order_by(FactoryVersion.id)).all()
    assert (outcome, again) == ("saved", "unchanged")
    assert [(v.default_moq, v.valid_to is None) for v in versions] == [
        (Decimal(100), False),
        (Decimal(120), True),
    ]
    assert queued(engine) == [{"all": False, "factories": [world["factory"]], "pairs": []}]
    assert len(journal(engine, "supply_planner.factory_saved")) == 2


def test_repeated_changes_of_one_scope_are_one_pending_recalculation(
    engine: Engine, world: dict[str, int]
) -> None:
    with Session(engine) as db:
        for weekdays in ((1, 2, 3, 4, 5), (1, 2, 3, 4, 5, 6)):
            logistics.save_calendar(db, ACTOR, world["factory"], weekdays, [], MANUAL, "set")
        db.commit()
    assert queued(engine) == [{"all": False, "factories": [world["factory"]], "pairs": []}]


def test_wrong_factory_values_are_refused(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        for values, reason in (
            (logistics.FactoryValues(world["maker"], "P", Decimal(0), None, True), "default_moq"),
            (
                logistics.FactoryValues(world["maker"], "P", None, Decimal(-1), True),
                "default_multiple",
            ),
            (logistics.FactoryValues(424242, "P", None, None, True), "manufacturer"),
        ):
            with pytest.raises(logistics.InvalidValue, match=reason):
                logistics.save_factory(db, ACTOR, None, values, MANUAL, "x")


def test_a_calendar_keeps_weekdays_and_closures_and_feeds_the_lead_time(
    engine: Engine, world: dict[str, int]
) -> None:
    closures = [
        logistics.ClosureValues(date(2027, 2, 4), date(2027, 2, 14), False, "Spring Festival"),
        logistics.ClosureValues(date(2026, 10, 1), date(2026, 10, 7), True, None),
    ]
    with Session(engine) as db:
        logistics.save_calendar(db, ACTOR, world["factory"], (5, 1, 2, 3, 4), closures, MANUAL, "x")
        logistics.save_route(db, ACTOR, None, route(world, "Sea"), MANUAL, "x")
        db.commit()
        calendar = logistics.calendar_of(logistics.current_calendars(db)[world["factory"]])
        lead = logistics.lead_time_of(logistics.current_routes(db)[0])
    assert calendar is not None and calendar.weekdays == frozenset({1, 2, 3, 4, 5})
    assert [c.start for c in calendar.closures] == [date(2026, 10, 1), date(2027, 2, 4)]
    # Order Monday 1 February 2027: preparation 1-2 February -> 3 February; production 30
    # working days: 3 February (1), closed 4-14, then 15-19 and 22-26 February (11), 1-5, 8-12,
    # 15-19 March (26), 22-25 March (30) -> 26 March; then 3 + 35 + 5 + 2 + 1 = 46 calendar days
    # -> 11 May 2027.
    assert arrival(date(2027, 2, 1), lead, calendar) == date(2027, 5, 11)


def test_wrong_calendars_are_refused(engine: Engine, world: dict[str, int]) -> None:
    backwards = logistics.ClosureValues(date(2027, 2, 14), date(2027, 2, 4), False, None)
    with Session(engine) as db:
        with pytest.raises(logistics.InvalidValue, match="weekdays"):
            logistics.save_calendar(db, ACTOR, world["factory"], (), [], MANUAL, "x")
        with pytest.raises(logistics.InvalidValue, match="weekdays"):
            logistics.save_calendar(db, ACTOR, world["factory"], (0, 8), [], MANUAL, "x")
        with pytest.raises(logistics.InvalidValue, match="closure_order"):
            logistics.save_calendar(db, ACTOR, world["factory"], (1,), [backwards], MANUAL, "x")
        assert db.scalars(select(FactoryCalendarVersion)).all() == []


def test_a_new_default_route_takes_the_mark_off_the_previous_one(
    engine: Engine, world: dict[str, int]
) -> None:
    """D-68: several routes of a pair, at most one default — moved, never two."""
    with Session(engine) as db:
        _, sea = logistics.save_route(db, ACTOR, None, route(world, "Sea"), MANUAL, "x")
        _, rail = logistics.save_route(
            db, ACTOR, None, route(world, "Rail", stages=(2, 30, 3, 18, 2, 2, 1)), MANUAL, "x"
        )
        # Another pair keeps its own default.
        logistics.save_route(
            db, ACTOR, None, route(world, "Sea local", warehouse_id=world["local"]), MANUAL, "x"
        )
        db.commit()
        current = {r.name: r.is_default for r in logistics.current_routes(db)}
        moved = db.scalars(
            select(RouteVersion).where(
                RouteVersion.route_id == sea, RouteVersion.valid_to.is_(None)
            )
        ).one()
    assert current == {"Rail": True, "Sea": False, "Sea local": True}
    assert moved.reason == "default moved to route Rail"
    assert rail is not None
    # Every route save and the mark taken off are journalled.
    assert len(journal(engine, "supply_planner.route_saved")) == 4


def test_an_inactive_route_is_never_the_default(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        logistics.save_route(db, ACTOR, None, route(world, "Sea"), MANUAL, "x")
        logistics.save_route(db, ACTOR, None, route(world, "Old", active=False), MANUAL, "x")
        db.commit()
        current = {r.name: r.is_default for r in logistics.current_routes(db)}
    assert current == {"Old": False, "Sea": True}


def test_wrong_routes_are_refused(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        for values, reason in (
            (route(world, "X", port_to_id=world["ningbo"]), "same_port"),
            (route(world, "X", warehouse_id=424242), "warehouse"),
            (route(world, "X", factory_id=424242), "factory"),
            (route(world, "X", port_from_id=424242), "port"),
            (route(world, "X", stages=(1, 2, 3)), "stages"),
            (route(world, "X", stages=(1, 2, 3, 366, 1, 1, 1)), "stage_days"),
            (route(world, "X", stages=(1, 2, 3, -1, 1, 1, 1)), "stage_days"),
        ):
            with pytest.raises(logistics.InvalidValue, match=reason):
                logistics.save_route(db, ACTOR, None, values, MANUAL, "x")


def test_missing_stage_days_stay_missing(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        logistics.save_route(
            db, ACTOR, None, route(world, "Sea", stages=(2, None, 3, 35, None, 2, 1)), MANUAL, "x"
        )
        db.commit()
        lead = logistics.lead_time_of(logistics.current_routes(db)[0])
    assert lead.missing() == ("production", "port_customs")


def test_route_and_port_changes_queue_their_pairs(engine: Engine, world: dict[str, int]) -> None:
    with Session(engine) as db:
        _, sea = logistics.save_route(db, ACTOR, None, route(world, "Sea"), MANUAL, "x")
        db.execute(delete(RecalcRequest))
        # The route moves to another warehouse: both pairs are touched.
        logistics.save_route(
            db, ACTOR, sea, route(world, "Sea", warehouse_id=world["local"]), MANUAL, "x"
        )
        db.commit()
    pair_main = [world["factory"], world["main"]]
    pair_local = [world["factory"], world["local"]]
    assert queued(engine) == [
        {"all": False, "factories": [], "pairs": sorted([pair_main, pair_local])}
    ]
    with Session(engine) as db:
        db.execute(delete(RecalcRequest))
        logistics.save_port(
            db, ACTOR, world["muuga"], logistics.PortValues("Muuga", "EEMUG", False), MANUAL, "x"
        )
        db.commit()
    assert queued(engine) == [{"all": False, "factories": [], "pairs": [pair_local]}]


# --- screen ------------------------------------------------------------------------------------


@pytest.fixture
def admin(engine: Engine, app: FastAPI, client: TestClient) -> TestClient:
    sign_in(client, make_person(engine, app, "sp_admin", ("supply_planner.admin",)))
    return client


def origin_form(**values: str) -> dict[str, str]:
    return {"origin": "manual", "reason": "Set up for planning", **values}


def test_the_screen_creates_a_route_and_shows_missing_stages(
    engine: Engine, world: dict[str, int], admin: TestClient
) -> None:
    form = origin_form(
        route_id="0",
        factory_id=str(world["factory"]),
        port_from_id=str(world["ningbo"]),
        port_to_id=str(world["muuga"]),
        warehouse_id=str(world["main"]),
        name="Sea",
        is_default="true",
        active="true",
        preparation_days="2",
        production_days="",
        to_port_days="3",
        sea_days="35",
        port_customs_days="5",
        to_warehouse_days="2",
        receiving_days="1",
    )
    response = post_form(admin, PAGE, "/supply-planner/admin/routes", form)
    assert [r.status_code for r in response.history] == [303]
    assert "Маршрут добавлен" in response.text
    assert "нет данных: Производство" in response.text
    with Session(engine) as db:
        (only,) = logistics.current_routes(db)
    assert (only.production_days, only.sea_days, only.is_default) == (None, 35, True)


def test_the_screen_refuses_unknown_fields_and_bad_numbers(
    engine: Engine, world: dict[str, int], admin: TestClient
) -> None:
    base = origin_form(
        factory_id="0",
        manufacturer_id=str(world["maker"]),
        name="Plant 2",
        active="true",
    )
    for form in (
        {**base, "default_moq": "-5"},
        {**base, "default_moq": "1e3"},
        {**base, "extra": "1"},
        {**base, "name": "  "},
    ):
        refused = post_form(admin, PAGE, "/supply-planner/admin/factories", form)
        assert refused.status_code == 422, form
    with Session(engine) as db:
        assert [f.name for f in logistics.current_factories(db)] == ["Plant 1"]


def test_closures_are_added_and_removed_on_the_screen(
    engine: Engine, world: dict[str, int], admin: TestClient
) -> None:
    factory = str(world["factory"])
    closure = origin_form(factory_id=factory, start="2027-02-04", end="2027-02-14", yearly="")
    del closure["yearly"]
    refused = post_form(admin, PAGE, "/supply-planner/admin/factories/calendar/closures", closure)
    assert refused.status_code == 422  # working weekdays first
    assert "Сначала задайте рабочие дни" in refused.text
    weekdays: dict[str, Any] = {
        **origin_form(factory_id=factory),
        "weekdays": ["1", "2", "3", "4", "5"],
    }
    assert (
        post_form(admin, PAGE, "/supply-planner/admin/factories/calendar", weekdays).status_code
        == 200
    )
    added = post_form(admin, PAGE, "/supply-planner/admin/factories/calendar/closures", closure)
    assert added.status_code == 200 and "2027-02-04" in added.text
    removed = post_form(
        admin,
        PAGE,
        "/supply-planner/admin/factories/calendar/closures/remove",
        origin_form(factory_id=factory, position="0"),
    )
    assert removed.status_code == 200
    with Session(engine) as db:
        versions = db.scalars(
            select(FactoryCalendarVersion).order_by(FactoryCalendarVersion.id)
        ).all()
    assert [len(v.closures) for v in versions] == [0, 1, 0]
    assert versions[-1].weekdays == [1, 2, 3, 4, 5]


def test_the_screen_needs_the_module_administrator(
    engine: Engine, app: FastAPI, client: TestClient, world: dict[str, int]
) -> None:
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    assert client.get(PAGE).status_code == 403
    refused = client.post(
        "/supply-planner/admin/ports", data=origin_form(port_id="0", name="Riga", active="true")
    )
    assert refused.status_code in {401, 403}
    with Session(engine) as db:
        assert [p.name for p in logistics.current_ports(db)] == ["Muuga", "Ningbo"]


def test_the_settings_section_links_the_screen(
    engine: Engine, world: dict[str, int], admin: TestClient
) -> None:
    assert f'href="{PAGE}"' in admin.get("/admin/settings").text
