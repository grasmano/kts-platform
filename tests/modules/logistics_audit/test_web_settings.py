"""The settings screen, run in Node against a fake DOM (R083, R082, R100, R046, R044).

``tests/js/settings_harness.js`` holds the fictional answers and the actions; this checks what the
screen sent and what it showed. Thresholds are checked before anything is sent (R046); a decimal
comma is sent as a point. Charge names come from invoices and are shown as text only: the fake
DOM refuses ``innerHTML``. Node is a developer tool, not a dependency of the application: without
it the tests are skipped.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    PROJECT_ROOT / "app" / "modules" / "logistics_audit" / "web" / "static" / "js" / "settings.js"
)
HARNESS = PROJECT_ROOT / "tests" / "modules" / "logistics_audit" / "js" / "settings_harness.js"
NODE = shutil.which("node")
MARKUP = "<b>Fee & more</b>"
URL = "/api/logistics-audit/settings/tolerances"

pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def run(scenario: str, language: str = "en") -> dict[str, Any]:
    assert NODE is not None
    finished = subprocess.run(
        [NODE, str(HARNESS), str(SCRIPT), scenario, language],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert finished.returncode == 0, finished.stderr
    result: dict[str, Any] = json.loads(finished.stdout)
    return result


def view(result: dict[str, Any], label: str) -> dict[str, Any]:
    found: dict[str, Any] = next(item for item in result["views"] if item["label"] == label)
    return found


def changes(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in result["sent"] if item["method"] in ("PUT", "DELETE")]


def test_r083_the_thresholds_and_their_exceptions_are_shown() -> None:
    start = view(run("show"), "start")
    assert (start["percent"], start["absolute"]) == ("10", "0.50")
    assert (start["weightPercent"], start["weightKg"]) == ("10", "1")
    assert "Road fee" in start["overrides"]
    assert "5" in start["overrides"] and "0.10" in start["overrides"]
    # A line that has its exception already is not offered again.
    assert start["options"] == ["", "Domestic services", "Fuel fee 0-20 kg", MARKUP]


def test_r083_the_global_threshold_is_saved_with_a_point() -> None:
    result = run("save")
    assert changes(result) == [
        {
            "method": "PUT",
            "url": URL,
            "json": {"charge": None, "percent": "12.5", "absolute": "1"},
        }
    ]
    end = view(result, "end")
    assert "Saved. It applies from the next check." in end["message"]
    assert (end["percent"], end["absolute"]) == ("12.5", "1.00")


def test_r100_the_weight_thresholds_are_saved_with_a_point() -> None:
    result = run("save_weight")
    assert changes(result) == [
        {
            "method": "PUT",
            "url": "/api/logistics-audit/settings/weight",
            "json": {"percent": "15", "kg": "2.5"},
        }
    ]
    end = view(result, "end")
    assert (end["weightPercent"], end["weightKg"]) == ("15", "2.5")
    assert "Saved. It applies from the next check." in end["message"]


def test_r046_a_weight_threshold_out_of_bounds_is_named_before_sending() -> None:
    result = run("save_weight_invalid")
    assert changes(result) == []
    assert "The weight is a number not below zero" in view(result, "end")["wtError"]


def test_r046_a_threshold_out_of_bounds_is_named_before_sending() -> None:
    result = run("save_invalid")
    assert changes(result) == []
    assert "The percent is a number from 0 to 100" in view(result, "click #tol-save")["tolError"]
    assert "The amount is a number not below zero" in view(result, "end")["tolError"]


def test_r045_a_refused_change_shows_why_with_its_code() -> None:
    assert "BAD. HINT. Error code: E2030" in view(run("save_refused"), "end")["message"]


def test_r082_an_exception_is_added_for_one_invoice_line() -> None:
    result = run("add_override")
    assert changes(result) == [
        {
            "method": "PUT",
            "url": URL,
            "json": {"charge": "Fuel fee 0-20 kg", "percent": "3", "absolute": "0.2"},
        }
    ]
    assert "Fuel fee 0-20 kg" in view(result, "end")["overrides"]


def test_r046_an_exception_without_its_line_is_not_sent() -> None:
    result = run("add_without_charge")
    assert changes(result) == []
    assert "Choose an invoice line." in view(result, "end")["ovrError"]


def test_r082_an_exception_is_removed_with_its_cross() -> None:
    result = run("remove_override")
    assert changes(result) == [{"method": "DELETE", "url": URL, "json": {"charge": "Road fee"}}]
    assert "No exceptions" in view(result, "end")["overrides"]


def test_r082_charge_names_are_shown_as_text() -> None:
    assert MARKUP in view(run("markup"), "start")["overrides"]


def test_r083_while_a_change_is_saved_nothing_else_can_be_started() -> None:
    result = run("busy")
    during = view(result, "click #tol-save")["disabled"]
    assert [name for name, off in during if not off] == []
    assert [name for name, off in view(result, "end")["disabled"] if off] == []


def test_r083_the_answer_to_an_earlier_opening_is_dropped() -> None:
    end = view(run("reopened"), "end")
    assert (end["percent"], end["absolute"]) == ("10", "0.50")


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize(
    "scenario", ["show", "empty", "save", "save_invalid", "add_without_charge"]
)
def test_r047_every_text_of_the_settings_comes_from_the_catalogue(
    scenario: str, language: str
) -> None:
    for snapshot in run(scenario, language)["views"]:
        for name in ("tolError", "wtError", "message", "overrides", "ovrError"):
            assert "ui." not in snapshot[name], (scenario, snapshot["label"], name)


# The backup card (R098) is gone: the platform backs up (WP8).


# --- the loaded files and the retention period (R097) -----------------------------------------

FILES_URL = "/api/logistics-audit/settings/files"


def deletions(result: dict[str, Any]) -> list[dict[str, Any]]:
    return [item for item in result["sent"] if item["url"] == FILES_URL and item["method"] != "GET"]


def test_r097_each_loaded_file_shows_what_it_holds_and_the_older_one_is_marked() -> None:
    """The period is 30 days; only the file loaded in June is older, and one action offers to
    delete it. Its name comes from the customer's file and is shown as text."""
    start = view(run("show"), "start")
    assert start["rtDays"] == "30"
    assert "BC00000001.xlsx" in start["files"] and "BC00000001: 2 shipments" in start["files"]
    assert "day 19.08.2026: 3 orders" in start["files"]
    assert MARKUP + ".xlsx" in start["files"]
    assert start["expired"] == ["4"]
    assert "older than the period" in start["files"]
    assert "Delete the files older than the period (1)" in start["files"]
    assert start["confirm"] == ""


def test_r097_without_a_period_nothing_is_marked_and_nothing_offered() -> None:
    start = view(run("files_no_period"), "start")
    assert (start["rtDays"], start["expired"]) == ("", [])
    assert "older than the period" not in start["files"]
    assert view(run("files_none"), "start")["files"] == "No files loaded."


def test_r097_a_deletion_is_confirmed_first_and_names_what_goes_with_the_file() -> None:
    """Invoice 1: 2 shipments, no orders, checks 3 and 5; the backups made earlier keep it."""
    result = run("delete_one")
    asked = view(result, 'click [data-delete-file="1"]')
    assert "Delete for good?" in asked["confirm"]
    assert "Files: BC00000001.xlsx." in asked["confirm"]
    assert "Deleted with them: 2 shipments, 0 orders" in asked["confirm"]
    assert "The checks that used these files are deleted too: No. 3 of" in asked["confirm"]
    assert "No. 5 of" in asked["confirm"]
    assert "Backups made earlier keep these data." in asked["confirm"]
    assert deletions(result) == [{"method": "DELETE", "url": FILES_URL, "json": {"files": [1]}}]
    end = view(result, "end")
    assert "Deleted: 1 files, 2 checks." in end["filesMessage"]
    assert "BC00000001.xlsx" not in end["files"]
    assert end["confirm"] == ""


def test_r097_nothing_is_deleted_without_the_confirmation() -> None:
    result = run("delete_cancel")
    assert "No. 3 of" in view(result, 'click [data-delete-file="2"]')["confirm"]
    assert deletions(result) == []
    assert view(result, "end")["confirm"] == ""


def test_r097_the_files_older_than_the_period_go_in_one_confirmed_action() -> None:
    result = run("delete_expired")
    asked = view(result, "click #delete-expired")
    assert f"Files: {MARKUP}.xlsx." in asked["confirm"]
    assert "0 shipments, 7 orders" in asked["confirm"]
    assert "No check used these files." in asked["confirm"]
    assert deletions(result) == [{"method": "DELETE", "url": FILES_URL, "json": {"files": [4]}}]


def test_r097_another_files_cross_replaces_the_confirmation() -> None:
    result = run("delete_two")
    confirm = view(result, "end")["confirm"]
    assert "Files: All orders 19.08.2026.xlsx." in confirm
    assert "BC00000001.xlsx" not in confirm
    assert deletions(result) == []


def test_r045_a_refused_deletion_says_why_with_its_code() -> None:
    end = view(run("delete_refused"), "end")
    assert "A CHECK RUNS." in end["filesMessage"] and "E1105" in end["filesMessage"]
    assert "BC00000001.xlsx" in end["files"]


def test_r097_while_files_are_deleted_nothing_else_can_be_started() -> None:
    result = run("delete_busy")
    during = view(result, "click #rt-save")["disabled"]
    assert [name for name, off in during if not off] == []
    assert [item for item in result["sent"] if item["method"] == "PUT"] == []
    assert [name for name, off in view(result, "end")["disabled"] if off] == []


def test_r097_the_retention_period_is_saved_and_cleared() -> None:
    saved = run("retention_save")
    assert [item for item in saved["sent"] if item["method"] == "PUT"] == [
        {"method": "PUT", "url": "/api/logistics-audit/settings/retention", "json": {"days": "90"}}
    ]
    assert view(saved, "end")["rtDays"] == "90"
    assert "Retention period saved." in view(saved, "end")["filesMessage"]
    cleared = run("retention_clear")
    assert [item["json"] for item in cleared["sent"] if item["method"] == "PUT"] == [{"days": ""}]
    end = view(cleared, "end")
    assert (end["rtDays"], end["expired"]) == ("", [])
    assert "Retention period cleared." in end["filesMessage"]


def test_r046_a_retention_period_that_is_not_whole_days_is_named_before_sending() -> None:
    result = run("retention_invalid")
    assert [item for item in result["sent"] if item["method"] == "PUT"] == []
    assert view(result, "end")["rtError"] == (
        "The period is a whole number of days from 1 to 36,500, or empty."
    )


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("scenario", ["show", "delete_one", "delete_expired", "retention_invalid"])
def test_r047_every_text_of_the_loaded_files_comes_from_the_catalogue(
    scenario: str, language: str
) -> None:
    for snapshot in run(scenario, language)["views"]:
        for name in ("files", "confirm", "filesMessage", "rtError"):
            assert "ui." not in snapshot[name], (scenario, snapshot["label"], name)


def test_the_settings_page_opens_the_screen_itself() -> None:
    """On the platform's settings page (owner, UAT of Gate 5) no tab opens the screen: the script
    asks for its data once, by itself."""
    result = run("page_opens")
    asked = [r["url"] for r in result["sent"] if r["method"] == "GET"]
    assert asked.count("/api/logistics-audit/settings/tolerances") == 1
