"""The forms script (``forms.js``), run in Node against browser stubs: date fields as DD.MM.YYYY
and the way back to the row just saved (owner, first setup 04.12.2026).

Expected values are worked out by hand from the calendar and the owner's request, not taken from
the script. Without Node the tests are skipped, and the skip is visible in the pytest summary.
"""

import json
import shutil
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from app.core.web.pages import format_day

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "app" / "core" / "web" / "static" / "js" / "forms.js"
HARNESS = PROJECT_ROOT / "tests" / "js" / "forms_harness.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def run(scenario: str) -> Any:
    assert NODE is not None
    finished = subprocess.run(
        [NODE, str(HARNESS), str(SCRIPT), scenario],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    return json.loads(finished.stdout)


def test_dates_convert_both_ways() -> None:
    result = run("conversions")
    assert result["iso"] == [
        "2026-12-02",
        "2026-12-02",  # one digit for the day
        "2026-12-02",  # a slash is taken too
        "2024-02-29",  # a leap year
        None,  # 2026 is not one
        None,  # April has 30 days
        None,
        None,  # ISO is not what people type here
        None,
        None,  # year 0206: would lose its zero on the way to ISO and clear the field
        "1900-01-01",
    ]
    assert result["shown"] == ["02.12.2026", "", "", ""]


def test_a_date_field_shows_and_sends_its_formats() -> None:
    result = run("field")
    # The browser's field stays beside the group, the group ends with the button.
    assert result["layout"] == ["date-field", "input-group input-group-sm", 2, True]
    # What people see: the stored date as DD.MM.YYYY, the label, the id and "required".
    assert result["shown"] == ["30.11.2026", "Confirmed on", "confirmed", True, "DD.MM.YYYY"]
    # What the form sends: the browser's field by its name, no longer required or focusable.
    assert result["native"] == ["confirmed_on", False, "", -1, "true"]
    assert result["button"] == ["PICK", False]
    assert result["steps"] == [
        ["2.12.2026", "02.12.2026", "2026-12-02", ""],
        ["31.02.2026", "31.02.2026", "", "INVALID"],
        ["05.12.2026", "05.12.2026", "", "RANGE"],  # after max = 04.12.2026
        ["", "", "", ""],
        ["abc", "abc", "", "INVALID"],
    ]
    # A date picked in the calendar comes back as DD.MM.YYYY and clears the error.
    assert result["picked"] == ["01.10.2026", ""]
    # The calendar starts at 1900, and a year before it is refused all the same.
    assert result["min"] == "1900-01-01"
    assert result["pickedEarly"] == ["01.01.1899", "", "INVALID"]
    # A date the field cannot show is refused, not taken for a cleared field (review of Gate 5).
    assert result["pickedLate"] == ["10000-01-01", "", "INVALID"]
    assert result["cleared"] == ["", "", ""]
    # The button and Alt+Down open the calendar.
    assert result["pickerOpened"] == 2


def test_without_a_calendar_the_button_is_hidden() -> None:
    result = run("noPicker")
    assert result == {"small": "input-group", "buttonHidden": True}


def test_only_a_posted_form_keeps_the_place() -> None:
    result = run("submit")
    post = result["post"]
    assert (post["page"], post["action"], post["y"]) == (
        "/catalog/reference",
        "/catalog/warehouses/role",
        1234,
    )
    assert result["get"] is None
    assert result["prevented"] is None  # a module script sent it itself
    # A one-time token in the address never reaches the tab's storage; sign-in keeps nothing.
    for name in ("markedOff", "accessToken", "login"):
        assert result[name] is None, name


def test_the_answer_opens_where_the_form_was() -> None:
    result = run("restore")
    same = result["samePage"]
    # At once: smooth scrolling would measure the messages before the page arrives.
    assert same["scrolled"] == [[900, "instant"]] and same["left"] is False
    # Only the message out of sight floats, with a close button; a success one goes by itself.
    assert same["flash"] == [
        ["alert alert-success flash__item alert-dismissible", "Saved", "CLOSE"]
    ]
    assert same["timers"] == [8000]
    assert same["afterClose"] == 0
    # An error page answers at the form's address: it opens there too.
    assert result["errorAtAction"]["scrolled"] == [[900, "instant"]]
    # Another page, or an old mark, opens at the top; the mark is used up either way.
    for name in ("otherPage", "stale"):
        assert result[name]["scrolled"] == [] and result[name]["flash"] is None
        assert result[name]["left"] is False


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        (date(2026, 12, 2), "02.12.2026"),
        ("2026-12-02", "02.12.2026"),
        (None, ""),
        ("", ""),
        ("—", "—"),  # a text passes as it is
        (datetime(2026, 12, 2, 22, 30, tzinfo=UTC), "03.12.2026 00:30"),  # Tallinn, UTC+2
        # Review of Gate 5: a quantity of eight digits is no date (Python reads it as YYYYMMDD).
        ("20261207", "20261207"),
        ("2026-W49-1", "2026-W49-1"),
        ("-20261207", "-20261207"),
        ("12.5", "12.5"),
    ],
)
def test_the_day_filter_shows_dates_the_european_way(value: object, shown: str) -> None:
    """Every screen shows DD.MM.YYYY (owner, 04.12.2026); ``x | day or "—"`` keeps its dash."""
    assert format_day(value) == shown
