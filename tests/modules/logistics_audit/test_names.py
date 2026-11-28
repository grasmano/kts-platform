"""Names on the screen people can read without us (R118, owner 29.09.2026).

A charge keeps the carrier's own name, as on the invoice, with its translation and meaning beside
it in the reader's language: a ``ui.charge.<name as on the invoice>`` text for every known charge
and for no other name, so an unknown charge shows no translation rather than a guessed one. A
check of the program has a plain name and a ``ui.rule_hint.<rule>`` text saying what it compares.

The expected lists are written out here, not taken from the code (review 4S-3c): a charge or a
check lost from the code must turn these tests red, not shrink them.
"""

import re

import pytest

from app.modules.logistics_audit.i18n import load_catalog
from app.modules.logistics_audit.importers.dpd_invoice import KNOWN_CHARGE_TYPES
from app.modules.logistics_audit.models import AuditRule

LANGUAGES = ("ru", "en")

# The 26 charges of eight real invoices, 31.05-15.09.2026, as docs/DATA_FINDINGS.md lists them.
INVOICE_CHARGES = frozenset(
    {
        "Forwarding services",
        "Exceeding the technical limitations",
        "Fuel fee 20-31,5 kg",
        "Fuel fee over 31,5 kg",
        "Fuel fee 0-20 kg",
        "Domestic services",
        "Security charge",
        "Ineffective collection",
        "Zone fee",
        "Energy fee",
        "Road fee",
        "Additional protection",
        "Non-standard parcel over 31,5 kg",
        "DPD guarantee",
        "Non-standard parcel",
        "Collection order",
        "Pickup order via Contact Center",
        "Weighing and weight verification fee",
        "Dodatkowa ochrona ubezpieczeniowa (5 000 zł - 20 000 zł)",
        "Non-standard parcel 0-31,5 kg",
        "Proof of delivery",
        "2nd zone delivery",
        "Additional payment for Domestic services",
        "3rd zone delivery",
        "Wrong/no phone number to recipient",
        "Unsortable shipment fee",
    }
)

# The seven checks of the analysis (PHASE3_PLAN, PHASE4_PLAN "4S-3c").
CHECKS = (
    "weight",
    "technical_limit",
    "base_price",
    "surcharge",
    "line_price",
    "other_charge",
    "disputed",
)


def texts(key: str) -> list[str | None]:
    return [load_catalog(language).get(key) for language in LANGUAGES]


def test_r013_the_program_knows_the_charges_of_the_invoices() -> None:
    assert len(INVOICE_CHARGES) == 26
    assert KNOWN_CHARGE_TYPES == INVOICE_CHARGES


@pytest.mark.parametrize("charge", sorted(INVOICE_CHARGES))
def test_r118_every_known_charge_has_its_translation(charge: str) -> None:
    ru, en = texts(f"ui.charge.{charge}")
    assert ru and en and ru != en, charge


def test_r118_no_translation_for_a_charge_we_do_not_know() -> None:
    for language in LANGUAGES:
        named = {
            key.removeprefix("ui.charge.")
            for key in load_catalog(language)
            if key.startswith("ui.charge.")
        }
        assert named == INVOICE_CHARGES, language


def test_r118_the_program_has_the_seven_checks() -> None:
    assert {rule.value for rule in AuditRule} == set(CHECKS)


@pytest.mark.parametrize("rule", CHECKS)
def test_r118_every_check_says_what_it_compares(rule: str) -> None:
    ru, en = texts(f"ui.rule_hint.{rule}")
    assert ru and en and ru != en, rule


def test_r123_no_text_calls_the_overweight_charge_a_technical_limit() -> None:
    """Review of 7699392 [P1]: "technical-limit charge" was left in English reasons. Only the
    translation of the invoice's own charge name says what its words mean."""
    allowed = "ui.charge.Exceeding the technical limitations"
    old_name = re.compile(r"техлимит|техническ\w* лимит|technical[\s-]*limit", re.IGNORECASE)
    left = [
        (language, key)
        for language in ("ru", "en")
        for key, text in load_catalog(language).items()
        if key != allowed and text and old_name.search(text)
    ]
    assert left == []
