"""Message catalogue completeness (R045, R047, R048)."""

import re
from pathlib import Path

import pytest

from app.core.i18n import LANGUAGES, REFERENCE_LANGUAGE
from app.modules.logistics_audit.audit import AuditAction
from app.modules.logistics_audit.errors import ErrorCode
from app.modules.logistics_audit.i18n import load_catalog, translate

PROJECT_ROOT = Path(__file__).resolve().parents[3]
MODULE = PROJECT_ROOT / "app" / "modules" / "logistics_audit"
PLACEHOLDER = re.compile(r"\{(\w+)\}")
CYRILLIC = re.compile(r"[Ѐ-ӿ]")


@pytest.mark.parametrize("language", [lang for lang in LANGUAGES if lang != REFERENCE_LANGUAGE])
def test_r048_every_catalogue_has_exactly_the_reference_keys(language: str) -> None:
    reference = load_catalog(REFERENCE_LANGUAGE)
    other = load_catalog(language)
    assert other.keys() == reference.keys()


def test_r047_reference_catalogue_has_no_gaps() -> None:
    empty = [key for key, text in load_catalog(REFERENCE_LANGUAGE).items() if not text]
    assert empty == []


@pytest.mark.parametrize("language", LANGUAGES)
def test_r048_placeholders_match_the_reference(language: str) -> None:
    reference = load_catalog(REFERENCE_LANGUAGE)
    for key, text in load_catalog(language).items():
        if text is None:
            continue
        assert set(PLACEHOLDER.findall(text)) == set(PLACEHOLDER.findall(reference[key] or "")), key


# The module's own codes; E1000-E1003 are the platform's codes and texts.
@pytest.mark.parametrize("code", [code for code in ErrorCode if code.value.startswith("E2")])
def test_r045_every_error_code_has_text_and_hint(code: ErrorCode) -> None:
    catalog = load_catalog(REFERENCE_LANGUAGE)
    assert catalog.get(f"error.{code.value}.message")
    assert catalog.get(f"error.{code.value}.hint")


@pytest.mark.parametrize("action", list(AuditAction))
def test_r042_every_audit_action_has_a_human_text(action: AuditAction) -> None:
    keys = load_catalog(REFERENCE_LANGUAGE).keys()
    assert any(key.startswith(f"audit.{action.value}.") for key in keys)


def test_r047_no_display_text_in_code() -> None:
    """Russian text in code means a display string bypassed the catalogue.

    Code comments are English by project rule, so Cyrillic anywhere in code is a finding.
    """
    web = MODULE / "web"
    sources = [
        *MODULE.rglob("*.py"),
        *web.rglob("*.html"),
        # The page's own scripts; third-party files in vendor/ are not ours to check.
        *(path for path in web.rglob("*.js") if "vendor" not in path.parts),
    ]
    offenders = [
        f"{path.relative_to(PROJECT_ROOT)}:{number}"
        for path in sources
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if CYRILLIC.search(line)
    ]
    assert offenders == []


def test_translate_formats_parameters() -> None:
    assert translate("error.E2001.message", "en", size_mb="25.0", limit_mb="20.0") == (
        "The file is too large: 25.0 MB, the limit is 20.0 MB."
    )


def test_missing_key_is_returned_as_is() -> None:
    # Looked up in the platform catalogue under the module's prefix (D-56).
    assert translate("no.such.key", "ru") == "logistics_audit.no.such.key"


def test_r045_missing_parameter_stays_visible_instead_of_failing() -> None:
    text = translate("error.E2011.message", "en", column="Weight")
    assert text == "Invalid value in column Weight, row {row}."
