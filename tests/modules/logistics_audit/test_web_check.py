"""The "Check" part of the screen, run in Node against a fake DOM (R108, R026, R028, R046).

``tests/js/check_harness.js`` holds the fictional answers and the actions; this checks what the
screen sent and what it showed. The person drops or picks files; the program tells an invoice
from an order file by itself; a file added by mistake is removed with a cross; "Check" sends
exactly the files on the lists (owner, 28.09.2026). File names come from the person's disk and are
shown as text only: the fake DOM refuses ``innerHTML``. Node is a developer tool, not a dependency
of the application: without it the tests are skipped.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = PROJECT_ROOT / "app" / "modules" / "logistics_audit" / "web" / "static" / "js" / "check.js"
HARNESS = PROJECT_ROOT / "tests" / "modules" / "logistics_audit" / "js" / "check_harness.js"
NODE = shutil.which("node")
MARKUP = "<i>bad</i>.xlsx"
ORDER_FILE = "All orders 19.08.2026.xlsx"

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


def posts(result: dict[str, Any], url: str) -> list[dict[str, Any]]:
    return [item for item in result["sent"] if item["method"] == "POST" and item["url"] == url]


def test_r108_the_check_starts_empty_and_says_what_to_add() -> None:
    result = run("fresh")
    start = view(result, "start")
    assert result["sent"] == []
    assert "No invoice added yet." in start["invoices"]
    assert "No order files added." in start["orders"]
    assert "Add a carrier invoice" in start["hint"]
    assert dict(start["disabled"])["check-button"] is True


def test_r108_files_are_sent_without_a_kind_and_sorted_by_what_they_are() -> None:
    result = run("add_and_check")
    assert [request["form"] for request in posts(result, "/api/logistics-audit/imports")] == [
        [["file", "a.xlsx"]],
        [["file", ORDER_FILE]],
        [["file", "orders.xlsx"]],
    ]
    added = view(result, "files #file-input")
    assert "a.xlsx — invoice BC00000001" in added["invoices"]
    # The file's number, the one E2043 names when two versions of an invoice are chosen.
    assert "No. 1 · a.xlsx" in added["invoices"]
    assert ORDER_FILE in added["orders"]
    assert "orders: 3" in added["orders"]
    # A day not taken from the name says where it comes from (R105).
    assert "by the file's saved date" in added["orders"]
    assert dict(added["disabled"])["check-button"] is False


def test_r108_check_sends_exactly_the_listed_files_and_shows_the_result() -> None:
    result = run("add_and_check")
    [request] = posts(result, "/api/logistics-audit/analyses")
    assert request["json"] == {"files": [1, 2, 3]}
    assert request["contentType"] == "application/json"
    assert result["shownChecks"] == [9]
    assert "Check saved: invoices BC00000001." in view(result, "end")["message"]


def test_r108_files_can_be_dropped_on_the_zone() -> None:
    result = run("drop")
    assert [request["form"] for request in posts(result, "/api/logistics-audit/imports")] == [
        [["file", "a.xlsx"]],
        [["file", ORDER_FILE]],
    ]
    assert "a.xlsx" in view(result, "end")["invoices"]


def test_r108_the_choose_button_opens_the_file_dialog() -> None:
    assert view(run("choose"), "click #choose-files")["dialogs"] == 1


def test_r046_order_files_alone_cannot_be_checked() -> None:
    end = view(run("orders_only"), "end")
    assert dict(end["disabled"])["check-button"] is True
    assert "Add a carrier invoice" in end["hint"]


def test_r108_an_invoice_alone_is_checked_and_the_missing_orders_are_named() -> None:
    result = run("invoice_only")
    added = view(result, "files #file-input")
    assert dict(added["disabled"])["check-button"] is False
    assert "Without order files the weight cannot be checked" in added["hint"]
    [request] = posts(result, "/api/logistics-audit/analyses")
    assert request["json"] == {"files": [1]}


def test_r108_a_file_removed_with_its_cross_is_not_checked() -> None:
    result = run("remove")
    removed = view(result, 'click [data-remove="2"]')
    assert ORDER_FILE not in removed["orders"]
    assert "No order files added." in removed["orders"]
    [request] = posts(result, "/api/logistics-audit/analyses")
    assert request["json"] == {"files": [1]}


def test_r045_a_refused_file_is_listed_apart_with_its_reason_and_can_be_dismissed() -> None:
    result = run("rejected")
    added = view(result, "files #file-input")
    assert f"{MARKUP}: NOT-KIND. HINT. Error code: E2041" in added["rejected"]
    assert MARKUP not in added["invoices"]
    assert dict(added["disabled"])["check-button"] is False
    assert view(result, "click .rejected-dismiss")["rejected"] == ""


def test_r027_the_same_file_twice_is_one_file_on_the_list() -> None:
    end = view(run("twice"), "end")
    assert end["invoices"].count("invoice BC00000001") == 1
    assert "a copy.xlsx is already on the list." in end["message"]


def test_r028_a_new_version_of_a_loaded_invoice_says_so() -> None:
    invoices = view(run("new_version"), "end")["invoices"]
    assert "A new version of the invoice loaded on" in invoices
    assert "(a.xlsx)" in invoices
    assert MARKUP in invoices


def test_r108_while_a_file_loads_nothing_else_can_be_started() -> None:
    result = run("busy")
    # The first snapshot with that label is after the first file; the second is mid-upload.
    loading = [item for item in result["views"] if item["label"] == "files #file-input"][1]
    assert f"{ORDER_FILE} — loading" in loading["loading"]
    assert ORDER_FILE not in loading["orders"]
    assert [name for name, off in loading["disabled"] if not off] == []
    assert "Wait until the files are loaded." in loading["hint"]
    end = view(result, "end")
    assert [name for name, off in end["disabled"] if off] == []


def test_r045_a_refused_check_shows_why_with_its_code() -> None:
    result = run("check_refused")
    end = view(result, "end")
    assert "TWICE. HINT. Error code: E2043" in end["message"]
    assert result["shownChecks"] == []
    assert dict(end["disabled"])["check-button"] is False


def test_r108_check_pressed_twice_checks_once() -> None:
    result = run("check_twice")
    assert len(posts(result, "/api/logistics-audit/analyses")) == 1
    assert result["shownChecks"] == [9]


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize(
    "scenario", ["fresh", "add_and_check", "rejected", "twice", "new_version", "busy"]
)
def test_r047_every_text_of_the_check_comes_from_the_catalogue(
    scenario: str, language: str
) -> None:
    for snapshot in run(scenario, language)["views"]:
        for name in (
            "loading",
            "invoices",
            "orders",
            "days",
            "rejected",
            "hint",
            "message",
            "button",
        ):
            assert "ui." not in snapshot[name], (scenario, snapshot["label"], name)


# --- the carrier and the order days (R115, R019, owner 29.09.2026) ---------------------------


def test_r115_an_invoice_shows_the_carrier_the_program_recognised() -> None:
    added = view(run("add_and_check"), "files #file-input")
    assert "a.xlsx — invoice BC00000001, carrier DPD" in added["invoices"]


def test_r019_the_order_days_and_their_gaps_are_shown_beside_the_files() -> None:
    """Order files for 7 and 19 August: the days between have none; the invoice runs to 21."""
    days = view(run("add_and_check"), "files #file-input")["days"]
    assert "Order files cover the days from 2026-08-07 to 2026-08-19." in days
    assert "2026-08-08" in days and "2026-08-18" in days
    assert "2026-08-07, " not in days
    assert "last order file is of 2026-08-19" in days


def test_r019_order_files_starting_after_the_invoice_are_warned_of() -> None:
    days = view(run("late_orders"), "end")["days"]
    assert "the order files only from 2026-08-21" in days


def test_r019_no_order_files_no_day_notes() -> None:
    assert view(run("invoice_only"), "end")["days"] == ""


# --- the layout (R116, owner 29.09.2026) ------------------------------------------------------


def test_r116_many_order_files_fold_into_one_line_and_open_on_request() -> None:
    result = run("many_orders")
    added = view(result, "files #file-input")
    folded = added["orders"]
    assert "Order files: 5" in folded
    assert "orders-03.xlsx" not in folded
    opened = [item for item in result["views"] if item["label"] == "click .orders-toggle"]
    assert "orders-03.xlsx" in opened[0]["orders"]
    assert "orders-03.xlsx" not in opened[1]["orders"]
    # The days stay in view whether the list is open or not.
    assert "from 2026-08-01 to 2026-08-05" in added["days"]


def test_r116_a_few_order_files_are_listed_as_they_are() -> None:
    orders = view(run("add_and_check"), "files #file-input")["orders"]
    assert "All orders 19.08.2026.xlsx" in orders
    assert "Order files:" not in orders


# --- a change of language (R125) -------------------------------------------------------------


def test_r125_the_taken_files_are_kept_over_a_change_of_language() -> None:
    """The refused file is not kept: it was never loaded."""
    kept = json.loads(run("keep_files")["session"]["kts.keep.check"])
    assert [(item["name"], item["answer"]["id"]) for item in kept] == [
        ("a.xlsx", 1),
        ("All orders 19.08.2026.xlsx", 2),
    ]


def test_r125_after_the_change_the_kept_files_are_back_and_checked() -> None:
    result = run("restored_files")
    start = view(result, "start")
    assert "a.xlsx" in start["invoices"]
    assert "All orders 19.08.2026.xlsx" in start["orders"]
    assert result["session"] == {}
    assert result["sent"] == [
        {"method": "POST", "url": "/api/logistics-audit/analyses", "json": {"files": [1, 2]},
         "contentType": "application/json"},
    ]  # fmt: skip


def test_r125_something_unreadable_kept_starts_the_check_empty() -> None:
    result = run("restored_broken")
    assert view(result, "start")["invoices"] == view(run("fresh"), "start")["invoices"]
    assert result["session"] == {}
