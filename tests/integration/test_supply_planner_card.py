"""The card of a product in a warehouse (WP6 slice 13; SUP-14, SP01, D-41). The world and its hand
calculation are those of ``test_supply_planner_run`` (168 to order). An override of value 0 for
the weeks of 1 and 8 March: J = 50, 50, 30, 10, -10, -30; J'_6 = -50, the window 6-9 gives
-50 … -110 -> Q = 110 -> 120 with the multiple of 24. The card shows it in the same response."""

import re
import secrets
from datetime import date
from decimal import Decimal
from unittest import mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.integrations.erply.models import SalesLine
from app.modules.supply_planner.services import forecast
from app.modules.supply_planner.services import run as planning_run
from tests.integration.conftest import make_person, other_client, post_form, sign_in
from tests.integration.test_supply_planner_run import NOW, factory, world

pytestmark = pytest.mark.db

__all__ = ["factory", "world"]


def origin(**fields: str) -> dict[str, str]:
    # Every form of the card carries its one-time token (review WP6 data).
    return {
        "origin": "manual",
        "reason": "Chain promotion moved",
        "submission": secrets.token_urlsafe(24),
        **fields,
    }


@pytest.fixture
def card(world: dict[str, int]) -> str:
    return f"/supply-planner/sku/{world['product']}/{world['main']}"


def test_sp01_an_override_recalculates_the_pair_in_the_same_response(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    before = client.get(card)
    assert before.status_code == 200 and "168" in before.text and "12.04.2027" in before.text
    # Owner, UAT of Gate 5: numbers of the calculation are shown with at most two places (form
    # fields keep the stored value: never rounded for a save).
    shown = re.sub(r'value="[^"]*"', "", before.text)
    # A number with three or more places, not a part of a date such as 02.12.2026.
    long_number = re.compile(r"(?<![\d.])\d+\.\d{3,}(?![\d.])")
    assert long_number.search(shown) is None, long_number.findall(shown)[:5]
    # Owner, UAT of Gate 5: the marks are two named forms, and no field is labelled with an
    # Erply field name.
    marks = before.text[before.text.index('id="card-marks"') :]
    assert "Товара не было в наличии" in marks and "Разовая продажа" in marks
    assert '<span class="form-label d-block">Строка документа</span>' in marks
    assert '<span class="form-label d-block">stableRowID</span>' not in marks
    # Every date of the summary is DD.MM.YYYY: earliest arrival, deadline, both ends of the
    # unavoidable period, the calculation steps (owner, 04.12.2026; review of Gate 5).
    summary = before.text[before.text.index('<dl class="row small">') :]
    summary = summary[: summary.index("</section>")]
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", summary)
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        response = post_form(
            client,
            card,
            f"{card}/overrides",
            origin(first_day="2027-03-01", last_day="2027-03-09", kind="value", amount="0"),
        )
    assert response.status_code == 200
    with Session(engine) as db:
        (current,) = planning_run.current_results(db)
        full = planning_run.results(db, planning_run.latest(db).id)  # type: ignore[union-attr]
    assert current.quantity == Decimal(120) and current.result["unavoidable"] == "30"
    assert full[0].quantity == Decimal(168)  # the full run stays as it was
    assert "120" in response.text
    # Taking the override back recalculates again: 168.
    with Session(engine) as db:
        (only,) = forecast.current_overrides(db, world["product"], world["main"])
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        post_form(client, card, f"{card}/overrides/off", origin(override_id=str(only.override_id)))
    with Session(engine) as db:
        (current,) = planning_run.current_results(db)
    assert current.quantity == Decimal(168)


def test_viewers_look_but_do_not_change(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    planning_run.run_all(factory, "test", NOW)
    sign_in(client, make_person(engine, app, "viewer", ("supply_planner.viewer",)))
    page = client.get(card)
    assert page.status_code == 200 and "Корректировки прогноза" in page.text
    assert f'action="{card}/overrides"' not in page.text
    refused = post_form(
        client, card, f"{card}/needs", origin(day="2027-03-15", quantity="10", source="Chain")
    )
    assert refused.status_code == 403
    assert client.get("/supply-planner/sku/424242/1").status_code == 404


def test_marks_needs_and_inbounds_are_checked(
    engine: Engine,
    app: FastAPI,
    client: TestClient,
    factory: sessionmaker[Session],
    world: dict[str, int],
    card: str,
) -> None:
    with Session(engine) as db:
        db.add(
            SalesLine(
                document_id=900,
                stable_row_id=1,
                doc_type="INVWAYBILL",
                doc_date=date(2027, 2, 2),
                warehouse_external_id=1,
                product_external_id=2,
                amount=Decimal(5),
            )
        )
        db.commit()
    sign_in(client, make_person(engine, app, "planner", ("supply_planner.editor",)))
    with mock.patch.object(planning_run, "utc_now", return_value=NOW):
        # Another product's line cannot be marked from this card.
        other = post_form(
            client,
            card,
            f"{card}/one-off",
            origin(document_id="900", stable_row_id="1", one_off="true"),
        )
        assert other.status_code == 404
        mine = post_form(
            client,
            card,
            f"{card}/one-off",
            origin(document_id="100", stable_row_id="1", one_off="true"),
        )
        assert mine.status_code == 200
        need = post_form(
            client,
            card,
            f"{card}/needs",
            origin(day="2027-03-17", quantity="40", source="Chain launch"),
        )
        assert need.status_code == 200 and "Chain launch" in need.text
        # An Erply warehouse gets its receipts from Erply.
        inbound = post_form(
            client, card, f"{card}/inbounds", origin(day="2027-03-20", quantity="5")
        )
        assert inbound.status_code == 422
        outage = post_form(
            client, card, f"{card}/outages", origin(start="2026-11-02", end="2026-11-08")
        )
        assert outage.status_code == 200
    planner = other_client(app)
    sign_in(planner, make_person(engine, app, "planner2", ("supply_planner.editor",)))
    bad = post_form(
        planner, card, f"{card}/needs", origin(day="2027-03-17", quantity="-1", source="x y")
    )
    assert bad.status_code == 422
