"""Message catalogues, error catalogue and settings."""

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import Settings
from app.core.errors import HTTP_STATUS, ErrorCode, describe
from app.core.i18n import (
    LANGUAGES,
    load_catalog,
    negotiate_language,
    pick_language,
    template,
    translate,
)


def test_catalogues_have_the_same_keys() -> None:
    keys = {language: set(load_catalog(language)) for language in LANGUAGES}
    assert keys["ru"] == keys["en"]


def test_reference_catalogue_has_no_gaps() -> None:
    assert all(isinstance(value, str) and value for value in load_catalog("ru").values())


@pytest.mark.parametrize("code", list(ErrorCode))
def test_every_error_code_has_status_and_texts(code: ErrorCode) -> None:
    assert code in HTTP_STATUS
    for language in LANGUAGES:
        view = describe(code, language)
        assert view.message != f"error.{code.value}.message"
        assert view.hint != f"error.{code.value}.hint"


def test_missing_key_returns_the_key() -> None:
    assert template("no.such.key", "en") == "no.such.key"


def test_missing_parameter_stays_visible(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(load_catalog("ru"), "test.greeting", "Hello, {name} from {city}")
    assert translate("test.greeting", "ru", city="Tallinn") == "Hello, {name} from Tallinn"


def test_language_negotiation() -> None:
    assert negotiate_language("en-GB,en;q=0.9", "ru") == "en"
    assert negotiate_language("de-DE", "ru") == "ru"
    assert negotiate_language(None, "en") == "en"


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("en;q=0, ru;q=1", "ru"),  # q=0: not acceptable
        ("de, en;q=0.5, ru;q=0.8", "ru"),  # highest weight wins
        ("en;q=0.7, ru;q=0.7", "en"),  # equal weights keep the order
        ("ru;q=0", "en"),  # nothing acceptable: the default
        ("en;q=abc, ru", "ru"),  # an unreadable weight counts as not acceptable
        ("en;q=nan, en;q=2, ru;q=0.1", "ru"),  # weights outside (0, 1] are refused
    ],
)
def test_language_negotiation_respects_weights(header: str, expected: str) -> None:
    assert negotiate_language(header, "en") == expected


def test_cookie_wins_over_browser_and_unknown_cookie_is_ignored() -> None:
    assert pick_language("en", "ru-RU", "ru") == "en"
    assert pick_language("xx", "en-US", "ru") == "en"


def test_database_url_is_masked() -> None:
    settings = Settings(database_url=SecretStr("postgresql+psycopg://u:topsecret@h/db"))
    assert "topsecret" not in repr(settings)
    assert "topsecret" not in str(settings.model_dump())


def test_project_env_file_is_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A .env with KTS_ values in the working directory must not configure the application.
    (tmp_path / ".env").write_text(
        "KTS_DATABASE_URL=postgresql+psycopg://from-dotenv/db\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("KTS_DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings()
