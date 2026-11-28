"""The settings API: money thresholds the person edits without a restart (R083, R082, R044, R046).

The global threshold starts at the installation's defaults, 10 % or 0.50 PLN (DECISIONS, Phase 3).
A price differs when either threshold is exceeded (R102). In the priced analysis of
``tests.builders.priced_analysis``, worked out by hand in ``test_api_shipments``, S3 is
overcharged 2.24 PLN, 12.6 %, and S2 undercharged 1.00 PLN, 10 %: with 50 % and 5.00 PLN neither
is flagged any more. Fictional throughout (R104).
"""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit.config import Settings
from tests.modules.logistics_audit.builders import priced_analysis
from tests.modules.logistics_audit.db import create_db_engine, create_session_factory

URL = "/api/logistics-audit/settings/tolerances"


@pytest.fixture
def factory(client: TestClient, settings: Settings) -> Iterator[sessionmaker[Session]]:
    engine = create_db_engine(settings)
    yield create_session_factory(engine)
    engine.dispose()


def put(client: TestClient, **body: Any) -> Any:
    return client.put(URL, json=body)


def journal(factory: sessionmaker[Session]) -> list[str]:
    with factory() as session:
        return [item.action for item in session.scalars(select(AuditLog))]


def test_r083_thresholds_start_at_the_installation_defaults(client: TestClient) -> None:
    body = client.get(URL).json()
    assert body["global"] == {"percent": "10", "absolute": "0.50"}
    assert body["overrides"] == []
    assert {"Road fee", "Fuel fee 20-31,5 kg", "Domestic services"} <= set(body["charges"])


def test_r083_the_global_threshold_is_changed_and_journaled(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    """A decimal comma is read as a point: the person types as they write."""
    response = put(client, charge=None, percent="12,5", absolute="1")
    assert response.status_code == 200
    assert response.json()["global"] == {"percent": "12.5", "absolute": "1.00"}
    assert client.get(URL).json()["global"] == {"percent": "12.5", "absolute": "1.00"}
    assert "tolerance.global_changed" in journal(factory)


def test_r082_an_override_is_added_and_removed(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    put(client, charge="Road fee", percent="5", absolute="0.1")
    assert client.get(URL).json()["overrides"] == [
        {"charge": "Road fee", "percent": "5", "absolute": "0.10"}
    ]
    response = client.request("DELETE", URL, json={"charge": "Road fee"})
    assert response.status_code == 200
    assert response.json()["overrides"] == []
    assert {"tolerance.override_changed", "tolerance.override_removed"} <= set(journal(factory))


@pytest.mark.parametrize(
    ("percent", "absolute"),
    [
        ("150", "1"),
        ("-1", "1"),
        ("10", "-0.5"),
        ("10", "0.505"),
        ("abc", "1"),
        ("10", ""),
        # Beyond what a money column holds: refused, not a failure of the program.
        ("10", "10000000000"),
    ],
)
def test_r046_a_threshold_out_of_bounds_is_refused_and_nothing_changes(
    client: TestClient, percent: str, absolute: str
) -> None:
    response = put(client, charge=None, percent=percent, absolute=absolute)
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2030")
    assert client.get(URL).json()["global"] == {"percent": "10", "absolute": "0.50"}


def test_r082_an_override_needs_a_charge_of_the_invoice(client: TestClient) -> None:
    response = put(client, charge="Fictional fee", percent="5", absolute="1")
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2031")


def test_r082_removing_an_override_that_is_not_there_is_not_found(client: TestClient) -> None:
    response = client.request("DELETE", URL, json={"charge": "Road fee"})
    assert (response.status_code, response.json()["error"]["code"]) == (404, "E1002")


def test_r083_a_new_threshold_rules_the_next_check_without_a_restart(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    put(client, charge=None, percent="50", absolute="5")
    run_id = priced_analysis(factory, settings, tmp_path)
    statuses = client.get(f"/api/logistics-audit/analyses/{run_id}").json()["shipments_by_status"]
    assert "OVERCHARGE" not in statuses
    assert "UNDERCHARGE" not in statuses


def test_a_change_from_another_site_is_refused(client: TestClient) -> None:
    response = client.put(
        URL,
        json={"charge": None, "percent": "0", "absolute": "0"},
        headers={"Origin": "http://evil.example"},
    )
    assert (response.status_code, response.json()["error"]["code"]) == (403, "E1004")


# --- weight thresholds on the screen (R100, owner 28.09.2026) ---------------------------------

WEIGHT_URL = "/api/logistics-audit/settings/weight"


def test_r100_weight_thresholds_start_at_the_installation_defaults(client: TestClient) -> None:
    """10 % and 1 kg: the owner's choice of 24.09.2026, kept in the installation's settings."""
    assert client.get(URL).json()["weight"] == {"percent": "10", "kg": "1"}


def test_r100_weight_thresholds_are_changed_and_journaled(
    client: TestClient, factory: sessionmaker[Session]
) -> None:
    response = client.put(WEIGHT_URL, json={"percent": "15", "kg": "2,5"})
    assert response.status_code == 200
    assert response.json()["weight"] == {"percent": "15", "kg": "2.5"}
    assert client.get(URL).json()["weight"] == {"percent": "15", "kg": "2.5"}
    assert "tolerance.weight_changed" in journal(factory)


@pytest.mark.parametrize(
    ("percent", "kg"),
    # The last is beyond what a measure column holds.
    [("150", "1"), ("10", "-1"), ("10", "0.0005"), ("x", "1"), ("10", "1000000")],
)
def test_r046_a_weight_threshold_out_of_bounds_is_refused(
    client: TestClient, percent: str, kg: str
) -> None:
    response = client.put(WEIGHT_URL, json={"percent": percent, "kg": kg})
    assert (response.status_code, response.json()["error"]["code"]) == (422, "E2030")
    assert client.get(URL).json()["weight"] == {"percent": "10", "kg": "1"}


def test_r100_a_new_weight_threshold_rules_the_next_check(
    client: TestClient, factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """S1 is 8 kg over its expected 4 kg: beyond 10 %, but not beyond 10 kg."""
    client.put(WEIGHT_URL, json={"percent": "10", "kg": "10"})
    run_id = priced_analysis(factory, settings, tmp_path)
    statuses = client.get(f"/api/logistics-audit/analyses/{run_id}").json()["shipments_by_status"]
    assert "WEIGHT_DISCREPANCY" not in statuses


def test_a_weight_change_from_another_site_is_refused(client: TestClient) -> None:
    response = client.put(
        WEIGHT_URL, json={"percent": "0", "kg": "0"}, headers={"Origin": "http://evil.example"}
    )
    assert (response.status_code, response.json()["error"]["code"]) == (403, "E1004")
