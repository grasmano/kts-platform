"""Numbers of a calculation on screens (owner, UAT of Gate 5: "24.111111111111111111111111" was
shown): at most two places, half up, no trailing zeros; texts that are not numbers pass."""

from decimal import Decimal

import pytest

from app.core.web.pages import format_number


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("24.111111111111111111111111", "24.11"),
        ("1.666666666666666666666666", "1.67"),
        ("-0.111111111111111111111111", "-0.11"),
        ("0.125", "0.13"),  # half up
        ("50.000000", "50"),
        ("0.001", "0"),
        ("-0.001", "0"),
        (Decimal("3000.50"), "3000.5"),
        (Decimal("37.611940298507462686567164"), "37.61"),
        (22, "22"),
        ("100", "100"),
    ],
)
def test_a_number_is_rounded_for_people(value: object, shown: str) -> None:
    assert format_number(value) == shown


@pytest.mark.parametrize("value", [None, True, "", "—", "SKU-12.50A", "2027-03-22", "1E+2", "NaN"])
def test_anything_else_passes_as_it_is(value: object) -> None:
    assert format_number(value) == value
