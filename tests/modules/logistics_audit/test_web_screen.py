"""The analysis screen, run in Node against a fake DOM and canned API answers (R087, R007, R086).

``tests/js/screen_harness.js`` holds the fictional answers and the clicks; this checks what the
screen asked for and what it showed. The fake DOM refuses ``innerHTML``: data from customer files
(charge names, file names, references) must reach the page as text, never as markup. Node is a
developer tool, not a dependency of the application: without it the tests are skipped.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = (
    PROJECT_ROOT / "app" / "modules" / "logistics_audit" / "web" / "static" / "js" / "screen.js"
)
HARNESS = PROJECT_ROOT / "tests" / "modules" / "logistics_audit" / "js" / "screen_harness.js"
NODE = shutil.which("node")
MARKUP = '<b onclick="x()">Fee & more</b>'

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


def test_r086_a_saved_analysis_chosen_in_the_history_is_shown_with_its_summary() -> None:
    result = run("results")
    assert result["fetched"][:2] == [
        "/api/logistics-audit/analyses",
        "/api/logistics-audit/analyses/7",
    ]
    start = view(result, "start")
    for figure in ("88.93 PLN", "8.00 PLN", "2.25 PLN", "BC00000001"):
        assert figure in start["summary"]
    # A prompt to choose, then the two saved analyses.
    assert len(start["options"]) == 3
    assert (start["emptyHidden"], start["resultHidden"]) == (True, False)


def test_r087_groups_put_findings_first_and_open_into_their_shipments() -> None:
    """Groups are ordered findings first; a group asks for exactly its own shipments."""
    result = run("results")
    groups = view(result, 'click [data-view="unchecked"]')["groups"]
    assert groups.index("Missing tariff") < groups.index("Missing data")
    assert "whole shipment" in groups
    # Only what could not be checked: the problem and "in order" groups stay off this tab.
    assert "Overcharge" not in groups and "In order" not in groups
    # Compared as the server reads them: the markup-like charge name must arrive whole.
    asked = [urlsplit(url) for url in result["fetched"] if "status=" in url]
    assert {url.path for url in asked} == {"/api/logistics-audit/analyses/7/shipments"}
    group = [("status", "MISSING_TARIFF"), ("rule", "line_price"), ("charge", MARKUP)]
    assert [parse_qsl(url.query, strict_parsing=True) for url in asked] == [
        [*group, ("page", "1"), ("page_size", "20")],
        [*group, ("page", "2"), ("page_size", "20")],
        [*group, ("page", "1"), ("page_size", "20")],
        [("status", "MISSING_DATA"), ("rule", "weight"), ("page", "1"), ("page_size", "20")],
    ]


def test_r120_a_list_goes_page_by_page_instead_of_growing() -> None:
    """25 shipments at 20 a page: page 2 takes the place of page 1, and back (R120)."""
    result = run("results")
    second = view(result, 'click [data-page="2"]')
    assert second["rowIds"] == ["12"]
    assert "Showing 21\u201325 of 25" in second["pagers"][0]
    assert view(result, 'click [data-page="1"]')["rowIds"] == ["11"]


def test_r007_card_shows_lines_verdicts_order_and_product() -> None:
    result = run("results")
    assert "/api/logistics-audit/analyses/7/shipments/11" in result["fetched"]
    card = view(result, 'click [data-shipment-id="11"]')
    assert "3100000000011" in card["title"]
    for part in (
        "WEIGHT-REASON-TEXT",
        "LINE-REASON-TEXT",
        "Domestic services",
        "All orders 19.08.2026.xlsx",
        "00-950",
        "TS-SMALL",
        "TEST-A",
        "7.41",
    ):
        assert part in card["card"]
    assert result["modalShown"] == 1


def test_r007_data_from_files_is_shown_as_text() -> None:
    """A charge name that looks like markup is shown as it is; the fake DOM refuses innerHTML."""
    result = run("results")
    assert MARKUP in view(result, 'click [data-view="unchecked"]')["groups"]
    assert MARKUP in view(result, 'click [data-shipment-id="11"]')["card"]


def test_r120_a_page_asked_for_earlier_and_answered_later_is_dropped() -> None:
    end = view(run("page_race"), "end")
    assert end["rowIds"] == ["11"]
    assert "Showing 1\u201320 of 25" in end["pagers"][0]


def test_r122_a_column_sorts_the_whole_list_ascending_then_descending() -> None:
    """The server sorts the whole list, not the page shown; the heading marks the direction."""
    result = run("sorting")
    assert result["fetched"][-2:] == [
        "/api/logistics-audit/analyses/7/shipments?sort=weight&order=asc&page=1&page_size=20",
        "/api/logistics-audit/analyses/7/shipments?sort=weight&order=desc&page=1&page_size=20",
    ]
    ascending = view(result, 'click [data-sort="weight"]')
    assert ascending["rowIds"] == ["13", "12", "11"]
    assert ascending["sortedBy"] == ["DPD weight, kg \u25b2 ascending"]
    descending = result["views"][-1]
    assert descending["rowIds"] == ["11", "12", "13"]
    assert descending["sortedBy"] == ["DPD weight, kg \u25bc descending"]


def test_r120_rows_per_page_are_chosen_kept_and_used_by_the_next_analysis() -> None:
    """50 chosen earlier in this browser; page 3 of 120; then "all", which is kept and used by
    the next analysis opened."""
    result = run("page_size")
    assert result["fetched"][2:] == [
        "/api/logistics-audit/analyses/7/shipments?view=problems&page=1&page_size=50",
        "/api/logistics-audit/analyses/7/shipments?view=problems&page=3&page_size=50",
        "/api/logistics-audit/analyses/7/shipments?view=problems&page=1&page_size=500",
        "/api/logistics-audit/analyses/5",
        "/api/logistics-audit/analyses/5/shipments?view=problems&page=1&page_size=500",
    ]
    assert "Showing 101\u2013120 of 120" in view(result, 'click [data-page="3"]')["pagers"][0]
    every = view(result, "change .page-size")
    assert every["rowIds"] == ["11", "12", "13"]
    assert "Showing 1\u2013120 of 120" in every["pagers"][0]
    assert every["stored"] == {"kts.pageSize": "0"}


def test_r120_all_rows_over_one_server_page_are_fetched_page_by_page() -> None:
    """501 shipments with "all" chosen: the server pages at 500, so the screen asks for page 2
    and shows all 501, the last one included (review WP3, cycle 2)."""
    result = run("all_pages")
    assert result["fetched"][2:] == [
        "/api/logistics-audit/analyses/7/shipments?view=problems&page=1&page_size=500",
        "/api/logistics-audit/analyses/7/shipments?view=problems&page=2&page_size=500",
    ]
    shown = result["views"][-1]["rowIds"]
    assert len(shown) == 501 and shown[-1] == "1500"


def test_r120_r122_a_whole_table_is_paged_and_sorted_on_the_screen() -> None:
    """25 technical-limit charges, DPD's weight 50.00 down to 26.00: 20 on page 1, five on page
    2; sorted by DPD's weight ascending the lightest, 26.00, comes first; asked for once."""
    result = run("limit_pages")
    first = view(result, 'click [data-view="limit"]')
    assert first["rowIds"] == [str(100 + index) for index in range(20)]
    second = view(result, 'click [data-page="2"]')
    assert second["rowIds"] == [str(120 + index) for index in range(5)]
    ascending = view(result, 'click [data-sort="dpd"]')
    assert ascending["rowIds"] == [str(124 - index) for index in range(20)]
    assert "Showing 1\u201320 of 25" in ascending["pagers"][0]
    assert result["views"][-1]["rowIds"] == [str(100 + index) for index in range(20)]
    assert sum(1 for url in result["fetched"] if url.endswith("/technical-limit")) == 1


def test_r122_products_sort_by_a_column() -> None:
    """By DPD's heaviest weight: SKU-A 44.52 before the other 48.00, then the other way."""
    result = run("products_tab")
    assert result["views"][-3]["productRows"] == ["SKU-A", MARKUP]
    assert result["views"][-1]["productRows"] == [MARKUP, "SKU-A"]


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("en", "Problems (2) Overweight (2 of 4) All shipments (3) Not checked (1) By product (2)"),
        (
            "ru",
            "Проблемы (2) Перевес (2 из 4) Все отправления (3) Не проверено (1) По товарам (2)",
        ),
    ],
)
def test_r123_r124_every_tab_has_its_figure_and_the_limit_is_overweight(
    language: str, expected: str
) -> None:
    """Overweight: questionable of charged; Not checked: shipments; By product: products."""
    assert view(run("tabs", language), "start")["tabs"] == expected


def test_r124_without_a_charge_the_overweight_tab_says_0() -> None:
    assert "Overweight (0)" in view(run("limit_left"), "start")["tabs"]


def test_r125_an_analysis_open_in_the_history_is_kept_over_a_change_of_language() -> None:
    kept = json.loads(view(run("keep_history"), "keep")["session"]["kts.keep.screen"])
    assert kept == {
        "tab": "history",
        "checkRunId": None,
        "check": None,
        "history": {
            "analysisId": "7",
            "view": "all",
            "q": "REF-11",
            "status": "OVERCHARGE",
            "charge": "",
        },
    }


def test_r125_after_the_change_the_same_analysis_opens_as_it_was() -> None:
    """Asked for once each: the history, the analysis, its list filtered and searched."""
    result = run("restore_history")
    assert result["fetched"] == [
        "/api/logistics-audit/analyses",
        "/api/logistics-audit/analyses/7",
        "/api/logistics-audit/analyses/7/shipments?status=OVERCHARGE&q=REF-11&page=1&page_size=20",
    ]
    start = view(result, "start")
    assert (start["historyHidden"], start["resultHidden"], start["selected"]) == (False, False, "7")
    assert (start["activeView"], start["search"]) == ("all", "REF-11")
    assert start["filters"][0]["value"] == "OVERCHARGE"
    assert start["rowIds"] == ["11"]
    assert start["session"] == {}


def test_r125_a_checks_result_comes_back_on_its_tab() -> None:
    result = run("restore_check")
    assert result["fetched"] == [
        "/api/logistics-audit/analyses/9",
        "/api/logistics-audit/analyses/9/technical-limit",
    ]
    start = view(result, "start")
    assert (start["checkHidden"], start["resultHidden"], start["activeView"]) == (
        False,
        False,
        "limit",
    )


def test_the_settings_tab_opens_from_the_platform_settings_link() -> None:
    """D-63: the module's section of the platform settings links to "#settings"."""
    start = view(run("hash_settings"), "start")
    assert (start["settingsHidden"], start["checkHidden"], start["settingsOpened"]) == (
        False,
        True,
        1,
    )
    assert view(run("results"), "start")["settingsOpened"] == 0


def test_r125_the_settings_open_again_and_the_history_is_remembered_too() -> None:
    result = run("restore_settings")
    start = view(result, "start")
    assert (start["settingsHidden"], start["settingsOpened"]) == (False, 1)
    back = view(result, "click #tab-history")
    assert (back["selected"], back["activeView"], back["rowIds"]) == ("7", "all", ["11"])


def test_r126_an_analysis_of_the_history_is_there_on_coming_back() -> None:
    """Through the settings and the check and back: the same analysis, tab and filter, asked for
    again (the history list, the analysis, its filtered list)."""
    result = run("history_back")
    back = view(result, "click #tab-history")
    assert (back["historyHidden"], back["resultHidden"], back["selected"]) == (False, False, "7")
    assert back["activeView"] == "all"
    assert back["filters"][0]["value"] == "OVERCHARGE"
    assert back["rowIds"] == ["11", "12"]
    assert result["fetched"][-3:] == [
        "/api/logistics-audit/analyses",
        "/api/logistics-audit/analyses/7",
        "/api/logistics-audit/analyses/7/shipments?status=OVERCHARGE&page=1&page_size=20",
    ]


def test_r126_a_choice_taken_back_is_not_remembered() -> None:
    """Analysis 7 is there on coming back; its choice is taken back; on coming back again the
    history is empty."""
    result = run("history_unchosen")
    assert view(result, "click #tab-history")["selected"] == "7"
    back = view(result, "end")
    assert (back["selected"], back["resultHidden"]) == ("", True)


def test_r126_a_checks_result_comes_back_on_the_tab_it_was_on() -> None:
    back = view(run("check_back"), "click #tab-check")
    assert (back["checkHidden"], back["resultHidden"], back["activeView"]) == (
        False,
        False,
        "limit",
    )


def test_r108_without_a_change_of_language_the_page_still_opens_empty() -> None:
    """A safeguard, green before R125 too: keeping is for a change of language only."""
    start = view(run("fresh"), "start")
    assert (start["resultHidden"], start["checkHidden"]) == (True, False)
    assert start["session"] == {}


def test_r121_tables_are_centred() -> None:
    """Data and headings in the middle: every table is centred and nothing is pushed right."""
    result = run("results")
    for label in (
        'click [data-view="unchecked"]',
        'click [data-group-index="0"]',
        'click [data-shipment-id="11"]',
    ):
        shown = view(result, label)
        assert shown["tables"]
        assert all("table-centered" in name for name in shown["tables"])
        assert shown["rightAligned"] == 0
    shown = view(run("limit_tab"), 'click [data-view="limit"]')
    assert all("table-centered" in name for name in shown["tables"])
    assert shown["rightAligned"] == 0


def test_r087_a_group_reopened_before_its_answer_shows_its_shipments_once() -> None:
    end = view(run("reopened"), "end")["groups"]
    assert end.count("3100000000011") == 1
    assert "Showing 1\u20131 of 1" in end


def test_r086_a_late_failure_of_an_analysis_no_longer_chosen_is_not_shown() -> None:
    result = run("stale_error")
    assert result["fetched"][:3] == [
        "/api/logistics-audit/analyses",
        "/api/logistics-audit/analyses/7",
        "/api/logistics-audit/analyses/5",
    ]
    end = view(result, "end")
    assert end["alert"] == ""
    assert "88.93 PLN" in end["summary"]


def test_r086_a_chosen_analysis_that_fails_leaves_nothing_of_the_previous_one() -> None:
    """The selector names one analysis; no figure of another may stay beside it."""
    end = view(run("switch_fails"), "end")
    assert "GONE." in end["alert"]
    assert "88.93" not in end["summary"]
    assert "Road fee" not in end["groups"]


def test_r086_a_chosen_analysis_is_loading_until_its_answer_arrives() -> None:
    result = run("switch_slow")
    waiting = view(result, "change #analysis-select")
    assert "88.93" not in waiting["summary"]
    assert "Road fee" not in waiting["groups"]
    assert "Loading" in waiting["summary"]
    assert "88.93 PLN" in view(result, "end")["summary"]


def test_r007_the_card_shows_the_shipment_opened_last() -> None:
    """The first card answers after the second: it must not replace it."""
    result = run("two_cards")
    end = view(result, "end")
    assert "3100000000012" in end["title"]
    assert "CARD-12-" in end["card"]
    assert "CARD-11-" not in end["card"]
    assert result["modalShown"] == 1


def test_r108_the_check_saved_last_stays_open_whatever_answers_last() -> None:
    """Two checks saved one after the other: the slower result of the first is dropped."""
    end = view(run("check_race"), "end")
    assert "BC00000012" in end["summary"]
    assert "BC00000008" not in end["summary"]


def test_r108_the_screen_opens_empty() -> None:
    """No earlier analysis and no loaded invoices greet the person (owner, 28.09.2026)."""
    result = run("fresh")
    start = view(result, "start")
    assert result["fetched"] == []
    assert (start["resultHidden"], start["checkHidden"], start["historyHidden"]) == (
        True,
        False,
        True,
    )
    assert start["summary"] == ""


def test_r108_a_saved_check_is_shown_under_the_files() -> None:
    result = run("check_result")
    shown = view(result, "show-check 9")
    assert result["fetched"][0] == "/api/logistics-audit/analyses/9"
    assert (shown["resultHidden"], shown["checkHidden"]) == (False, False)
    assert "BC00000001" in shown["summary"]


def test_r086_the_history_lists_saved_analyses_without_opening_one() -> None:
    result = run("history")
    start = view(result, "start")
    assert result["fetched"] == ["/api/logistics-audit/analyses"]
    assert (start["checkHidden"], start["historyHidden"], start["resultHidden"]) == (
        True,
        False,
        True,
    )
    assert start["selected"] == ""
    assert len(start["options"]) == 3


def test_r108_the_history_hides_the_check_result_and_the_check_shows_it_again() -> None:
    result = run("check_result")
    in_history = view(result, "click #tab-history")
    assert (in_history["resultHidden"], in_history["summary"]) == (True, "")
    back = view(result, "click #tab-check")
    assert back["resultHidden"] is False
    assert "BC00000001" in back["summary"]
    assert result["fetched"][-2] == "/api/logistics-audit/analyses/9"


def test_r108_a_check_saved_while_the_history_is_open_waits_for_the_check_tab() -> None:
    result = run("check_in_history")
    assert view(result, "show-check 9")["resultHidden"] is True
    assert "BC00000001" in view(result, "click #tab-check")["summary"]


def test_r086_another_saved_analysis_can_be_opened() -> None:
    result = run("results")
    # The summary, then the list of its problems tab.
    assert result["fetched"][-2:] == [
        "/api/logistics-audit/analyses/5",
        "/api/logistics-audit/analyses/5/shipments?view=problems&page=1&page_size=20",
    ]


def test_r087_no_saved_analysis_yet_says_so() -> None:
    result = run("empty")
    assert result["fetched"] == ["/api/logistics-audit/analyses"]
    assert view(result, "start")["emptyHidden"] is False


def test_r045_a_refusal_is_shown_with_its_message_and_hint() -> None:
    result = run("failing")
    assert "MESSAGE. HINT." in view(result, "start")["alert"]
    assert "Error code: E1002" in view(result, "start")["alert"]


@pytest.mark.parametrize("language", ["ru", "en"])
@pytest.mark.parametrize("scenario", ["results", "limit_tab", "products_tab", "filters"])
def test_r047_every_text_on_the_screen_comes_from_the_catalogue(
    language: str, scenario: str
) -> None:
    """A missing catalogue key would show up as the key itself."""
    result = run(scenario, language)
    for snapshot in result["views"]:
        for name in ("summary", "groups", "shipments", "card", "title", "alert"):
            assert "ui." not in snapshot[name], (snapshot["label"], name)
        assert all("ui." not in option for option in snapshot["options"])


# --- the four figures, the tabs and the search (R110, R109) -----------------------------------


def test_r110_the_summary_is_four_figures_and_what_is_owed_to_us() -> None:
    summary = view(run("tabs"), "start")["summary"]
    for part in (
        "Invoice total",
        "88.93 PLN",
        "Shipments checked",
        "With problems",
        "Possibly overpaid",
        "8.00 PLN",
        "Underpaid, in our favour: 2.25 PLN",
    ):
        assert part in summary


def test_r110_the_problems_tab_opens_first_most_at_stake_on_top() -> None:
    result = run("tabs")
    start = view(result, "start")
    assert (
        result["fetched"][2]
        == "/api/logistics-audit/analyses/7/shipments?view=problems&page=1&page_size=20"
    )
    assert "3100000000011" in start["shipments"]
    assert "5.76" in start["shipments"]
    assert start["groups"] == ""
    for label in ("Problems (2)", "All shipments (3)", "Not checked", "By product"):
        assert label in start["tabs"]


def test_r109_search_asks_within_the_open_tab() -> None:
    result = run("tabs")
    found = view(result, "type-search REF-12")
    assert result["fetched"][3] == (
        "/api/logistics-audit/analyses/7/shipments?view=problems&q=REF-12&page=1&page_size=20"
    )
    assert "3100000000012" in found["shipments"]
    assert "3100000000011" not in found["shipments"]


def test_r110_not_checked_is_one_line_per_reason() -> None:
    unchecked = view(run("tabs"), 'click [data-view="unchecked"]')
    assert "Road fee" in unchecked["groups"]
    assert MARKUP not in unchecked["groups"]
    assert "In order" not in unchecked["groups"]
    assert unchecked["shipments"] == ""


def test_r109_a_search_from_a_tab_of_groups_looks_in_all_shipments() -> None:
    result = run("tabs")
    found = view(result, "type-search REF-13")
    assert (
        "/api/logistics-audit/analyses/7/shipments?q=REF-13&page=1&page_size=20"
        in result["fetched"]
    )
    assert "3100000000013" in found["shipments"]
    # The all tab keeps the search until it is cleared.
    assert view(result, 'click [data-view="all"]')["search"] == "REF-13"


def test_r110_another_analysis_opens_on_its_problems_without_the_old_search() -> None:
    end = view(run("tabs"), "change #analysis-select")
    assert end["search"] == ""
    assert (
        "/api/logistics-audit/analyses/5/shipments?view=problems&page=1&page_size=20"
        in run("tabs")["fetched"]
    )


def test_r109_the_answer_to_an_older_search_is_dropped() -> None:
    end = view(run("search_race"), "end")["shipments"]
    assert "3100000000012" in end
    assert "3100000000011" not in end


def test_r089_the_report_of_the_open_analysis_is_offered_for_download() -> None:
    result = run("tabs")
    assert view(result, "start")["exportHref"] == "/api/logistics-audit/analyses/7/export"
    assert (
        view(result, "change #analysis-select")["exportHref"]
        == "/api/logistics-audit/analyses/5/export"
    )
    assert view(run("fresh"), "start")["exportHref"] is None


def test_r083_the_settings_tab_opens_its_part_and_hides_the_result() -> None:
    result = run("settings")
    opened = view(result, "click #tab-settings")
    assert (opened["settingsHidden"], opened["checkHidden"], opened["historyHidden"]) == (
        False,
        True,
        True,
    )
    assert (opened["resultHidden"], opened["settingsOpened"]) == (True, 1)
    back = view(result, "click #tab-check")
    assert (back["settingsHidden"], back["resultHidden"]) == (True, False)


def test_r116_the_empty_result_column_says_where_the_result_will_appear() -> None:
    """Before a check the right column is not blank; once a result is shown the hint goes."""
    assert view(run("fresh"), "start")["placeholderHidden"] is False
    result = run("check_result")
    assert view(result, "show-check 9")["placeholderHidden"] is True
    assert view(result, "click #tab-history")["placeholderHidden"] is True


# --- the technical limit tab (R112) -------------------------------------------------------------


def test_r112_the_limit_tab_sums_up_and_lists_the_doubtful_charges_first() -> None:
    result = run("limit_tab")
    assert "/api/logistics-audit/analyses/7/technical-limit" in result["fetched"]
    shown = view(result, 'click [data-view="limit"]')["shipments"]
    for part in (
        "74.20",
        # Apart from the doubtful ones: DPD's own weight is not over the limit (review 4S-3a).
        "No basis, not even DPD's weight is over the limit: 1, 17.00 PLN",
        "Doubtful by our weight: 1, 18.20 PLN",
        "Our weight unknown: 1",
        "3100000000011",
        "60 \u00d7 40 \u00d7 30",
        "14.40",
        "44.52",
        "18.20",
        "Doubtful",
        "No data",
        MARKUP,
    ):
        assert part in shown, part
    assert shown.index("3100000000011") < shown.index("3100000000013")


def test_r112_a_row_of_the_limit_tab_opens_its_card() -> None:
    result = run("limit_tab")
    assert result["fetched"][-1] == "/api/logistics-audit/analyses/7/shipments/11"
    assert result["modalShown"] == 1


def test_r112_a_late_answer_of_the_limit_tab_left_is_dropped() -> None:
    end = view(run("limit_left"), "end")["shipments"]
    assert "technical limit" not in end.lower()


# --- the card: our weight step by step, what is wrong in red (R114, R118) -----------------------


def test_r114_the_card_reckons_our_weight_step_by_step() -> None:
    card = view(run("results"), 'click [data-shipment-id="11"]')["card"]
    steps = (
        "How our weight was reckoned",
        "Box from the product master: 20 \u00d7 25 \u00d7 50 cm.",
        "Volumetric weight: 20 \u00d7 25 \u00d7 50 / 6000 = 4.17 kg.",
        "Gross weight: 4.00 kg.",
        "Our weight is the gross 4.00 kg: volumetric weight counts only above 10.00 kg.",
        "DPD's weight on the invoice: 12.00 kg; +8.00 kg (+200.0%) from ours, more than allowed.",
        "Conclusion: DPD's weight differs from ours.",
    )
    for part in steps:
        assert part in card, part
    assert [card.index(part) for part in steps] == sorted(card.index(part) for part in steps)


def test_r118_the_card_marks_what_is_wrong_in_red() -> None:
    red = " | ".join(view(run("results"), 'click [data-shipment-id="11"]')["cardRed"])
    for part in (
        "DPD's weight on the invoice: 12.00 kg",
        "Conclusion: DPD's weight differs from ours.",
        "WEIGHT-REASON-TEXT",
        "Expected: 4 kg",
        "LINE-REASON-TEXT",
        "7.41",
    ):
        assert part in red, part
    for part in ("Gross weight", "BASE-REASON-TEXT", "17.76"):
        assert part not in red, part


# --- names people can read: checks with "?", charges with their translation (R118) ------------


def english(key: str) -> str:
    text: str = json.loads(
        (PROJECT_ROOT / "app" / "modules" / "logistics_audit" / "i18n" / "en.json").read_text(
            "utf-8"
        )
    )[key]
    return text


def test_r118_a_known_charge_keeps_its_name_and_has_its_translation_beside() -> None:
    """The groups: Road fee is known, the markup charge is not and gets no guessed translation;
    every check has its "?"."""
    shown = view(run("results"), 'click [data-view="unchecked"]')
    assert "Road fee" in shown["groups"]
    assert sorted(shown["groupHints"]) == sorted(
        [
            english("ui.charge.Road fee"),
            english("ui.rule_hint.surcharge"),
            english("ui.rule_hint.line_price"),
            english("ui.rule_hint.weight"),
        ]
    )


def test_r118_the_card_explains_its_charges_and_checks() -> None:
    """Lines first — Domestic services is known, the markup charge is not — then the checks."""
    hints = view(run("results"), 'click [data-shipment-id="11"]')["cardHints"]
    assert hints == [
        english("ui.charge.Domestic services"),
        english("ui.rule_hint.weight"),
        english("ui.rule_hint.base_price"),
        english("ui.rule_hint.line_price"),
    ]


# --- the "By product" tab (R113) ---------------------------------------------------------------


def test_r113_the_product_tab_takes_the_place_of_the_charge_groups() -> None:
    tabs = view(run("products_tab"), "start")["tabs"]
    assert "By product" in tabs
    assert "By charge" not in tabs


def test_r113_each_product_shows_our_weight_and_the_spread_of_dpd_weights() -> None:
    result = run("products_tab")
    assert "/api/logistics-audit/analyses/7/products" in result["fetched"]
    shown = view(result, 'click [data-view="products"]')["shipments"]
    for part in (
        "SKU-A",
        "14.00\u201314.40",
        "15.00",
        "27.29",
        "44.52",
        "1, doubtful 1",
        "Not linked to a product: 1",
        MARKUP,
    ):
        assert part in shown, part
    assert shown.index("SKU-A") < shown.index(MARKUP)
    # Our weight of a product billed evenly is one figure, not a range.
    assert "48.00\u201348.00" not in shown


def test_r113_a_product_opens_its_shipments_side_by_side() -> None:
    result = run("products_tab")
    shown = view(result, 'click [data-product-index="0"]')
    listed = shown["shipments"]
    assert (
        listed.index("4200000000021")
        < listed.index("4200000000026")
        < listed.index("4200000000023")
    )
    red = " | ".join(shown["shipmentsRed"])
    assert "44.52" in red and "22.34" in red and "Doubtful" in red
    assert "4200000000023" not in red


def test_r113_a_shipment_of_a_product_opens_its_card() -> None:
    result = run("products_tab")
    assert result["fetched"][-1] == "/api/logistics-audit/analyses/7/shipments/21"
    assert result["modalShown"] == 1


def test_r113_a_late_answer_of_the_product_tab_left_is_dropped() -> None:
    end = view(run("products_left"), "end")["shipments"]
    assert "SKU-A" not in end


def test_r113_an_empty_product_tab_still_counts_the_shipments_without_a_product() -> None:
    """Review 4S-4a: no product at all is when the count matters most."""
    shown = view(run("products_empty"), 'click [data-view="products"]')["shipments"]
    assert "No shipment of this check is linked to a product" in shown
    assert "Not linked to a product: 3" in shown


# --- filters of "All shipments" (R119) ----------------------------------------------------------


def filter_url(**query: str) -> str:
    """The list asked for, as the server reads it: status, then charge, search and page."""
    parts = [f"{key}={value}" for key, value in query.items()]
    return "/api/logistics-audit/analyses/7/shipments?" + "&".join(
        [*parts, "page=1", "page_size=20"]
    )


def test_r119_all_shipments_filter_by_status_and_by_charge() -> None:
    result = run("filters")
    shown = view(result, 'click [data-view="all"]')
    status, charge = shown["filters"]
    # The statuses the analysis has, findings first; the charges of its invoice lines.
    assert status == {
        "value": "",
        "options": ["Any status", "Overcharge", "Missing tariff", "In order"],
    }
    assert charge == {"value": "", "options": ["Any charge", MARKUP, "Road fee"]}
    asked = [urlsplit(url) for url in result["fetched"] if "shipments?" in url]
    assert [parse_qsl(url.query, strict_parsing=True) for url in asked][1:5] == [
        [("page", "1"), ("page_size", "20")],
        [("status", "OVERCHARGE"), ("page", "1"), ("page_size", "20")],
        [("status", "OVERCHARGE"), ("charge", MARKUP), ("page", "1"), ("page_size", "20")],
        [("status", "OVERCHARGE"), ("charge", MARKUP), ("q", "REF-11"), ("page", "1"),
         ("page_size", "20")],
    ]  # fmt: skip
    chosen = view(result, "change #filter-charge")["filters"]
    assert [item["value"] for item in chosen] == ["OVERCHARGE", MARKUP]


def test_r119_filters_belong_to_all_shipments_only() -> None:
    result = run("filters")
    assert view(result, 'click [data-view="problems"]')["filters"] == [None, None]


def test_r119_another_analysis_starts_without_filters() -> None:
    result = run("filters")
    assert result["fetched"][-1] == "/api/logistics-audit/analyses/5/shipments?page=1&page_size=20"
    end = view(result, "end")["filters"]
    assert [item["value"] for item in end] == ["", ""]
