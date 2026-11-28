"""NBP exchange rates by day (R074i, R008): loading saved API answers, fetching them, and the
rate for a sending day.

The rule under test was established on the August invoice (docs/DECISIONS.md, decisions of
24.09.2026): an amount in EUR is converted at the mid rate of NBP table A published on the sending
day itself; a day without a table (Saturday, holiday) takes the last table before it. That
fallback is allowed only where a loaded answer proves no table was published that day.

Rates here are invented (``tests/builders.py``) and every expected value is written out by hand.
"""

import hashlib
import json
from collections.abc import Callable, Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.models import AuditLog
from app.modules.logistics_audit import rates_cli
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.models import ExchangeRate, RateFile
from app.modules.logistics_audit.services import rates
from app.modules.logistics_audit.services.rates import (
    RateMatch,
    fetch_rates,
    load_rates,
    rate_for_day,
)
from tests.modules.logistics_audit.builders import FRIDAY_RATE, MONDAY_RATE, nbp_answer, nbp_rate
from tests.modules.logistics_audit.db import (
    create_db_engine,
    create_session_factory,
    upgrade_database,
)

SATURDAY = date(2030, 1, 5)
SUNDAY = date(2030, 1, 6)
FRIDAY = date(2030, 1, 4)
MONDAY = date(2030, 1, 7)


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    settings.ensure_directories()
    upgrade_database(settings)
    db = create_db_engine(settings)
    yield db
    db.dispose()


@pytest.fixture
def factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


def write(path: Path, answer: bytes) -> Path:
    path.write_bytes(answer)
    return path


def weekend_file(tmp_path: Path) -> Path:
    return write(tmp_path / "weekend.json", nbp_answer([FRIDAY_RATE, MONDAY_RATE]))


def journal(factory: sessionmaker[Session]) -> list[tuple[str, str, dict[str, object]]]:
    with factory() as session:
        return [
            (entry.action, entry.outcome, entry.details)
            for entry in session.scalars(
                select(AuditLog).where(AuditLog.action.like("rates.%")).order_by(AuditLog.id)
            )
        ]


# --- loading ---------------------------------------------------------------------------------


def test_r074i_saved_answer_loads_every_table_with_its_number_and_provenance(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = weekend_file(tmp_path)
    result = load_rates(factory, settings, path)
    assert (result.currency, result.days, result.added, result.duplicate) == ("EUR", 2, 2, False)
    assert (result.first_day, result.last_day) == (FRIDAY, MONDAY)
    with factory() as session:
        stored = [
            (rate.currency, rate.effective_date, rate.mid, rate.table_no)
            for rate in session.scalars(select(ExchangeRate).order_by(ExchangeRate.effective_date))
        ]
        source = session.get_one(RateFile, result.file_id)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        # The evidence is kept under a name made from its content, never the name it came with.
        assert (source.source_name, source.sha256) == (
            f"nbp_a_eur_2030-01-04_2030-01-07_{digest[:12]}.json",
            digest,
        )
        assert (source.table, source.currency, source.first_day, source.last_day) == (
            "A",
            "EUR",
            FRIDAY,
            MONDAY,
        )
    assert stored == [
        ("EUR", FRIDAY, Decimal("9.0001"), "003/A/NBP/2030"),
        ("EUR", MONDAY, Decimal("9.0002"), "004/A/NBP/2030"),
    ]
    assert journal(factory) == [("rates.loaded", "success", {"rows": 2, "imported": 2})]


def test_r074i_loaded_answer_is_kept_in_the_rates_folder_after_the_original_is_gone(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """A rate in use must keep its evidence: a copy of the exact bytes, whose hash is stored."""
    path = weekend_file(tmp_path)
    answer = path.read_bytes()
    result = load_rates(factory, settings, path)
    path.unlink()
    with factory() as session:
        source = session.get_one(RateFile, result.file_id)
        kept = settings.rates_dir / source.source_name
    assert kept.read_bytes() == answer
    assert hashlib.sha256(kept.read_bytes()).hexdigest() == source.sha256
    assert list(settings.rates_dir.iterdir()) == [kept]


def test_r074i_answer_already_in_the_rates_folder_is_not_copied_again(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    settings.rates_dir.mkdir(parents=True)
    path = write(settings.rates_dir / "saved.json", nbp_answer([FRIDAY_RATE, MONDAY_RATE]))
    result = load_rates(factory, settings, path)
    with factory() as session:
        assert session.get_one(RateFile, result.file_id).source_name == "saved.json"
    assert list(settings.rates_dir.iterdir()) == [path]


def test_r074i_refused_answer_leaves_no_copy(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_rates(factory, settings, write(tmp_path / "a.json", nbp_answer([FRIDAY_RATE])))
    before = sorted(settings.rates_dir.iterdir())
    changed = nbp_rate("2030-01-04", "9.0009", "003/A/NBP/2030")
    with pytest.raises(AppError):
        load_rates(factory, settings, write(tmp_path / "b.json", nbp_answer([changed])))
    with pytest.raises(AppError):
        load_rates(factory, settings, write(tmp_path / "c.json", b"not json"))
    assert sorted(settings.rates_dir.iterdir()) == before


def test_r074i_rate_is_read_as_written_never_through_binary_float(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    # 9.100001 has no exact binary form; six decimals is the most a rate may carry.
    path = write(
        tmp_path / "six.json", nbp_answer([nbp_rate("2030-01-04", "9.100001", "003/A/NBP/2030")])
    )
    load_rates(factory, settings, path)
    with factory() as session:
        found = rate_for_day(session, "EUR", FRIDAY)
    assert found is not None and found.mid == Decimal("9.100001")


def test_r074i_same_file_again_changes_nothing(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    path = weekend_file(tmp_path)
    first = load_rates(factory, settings, path)
    again = load_rates(factory, settings, path)
    assert (again.file_id, again.added, again.duplicate) == (first.file_id, 0, True)
    with factory() as session:
        assert len(session.scalars(select(RateFile)).all()) == 1
        assert len(session.scalars(select(ExchangeRate)).all()) == 2


def test_r074i_overlapping_answer_with_the_same_tables_adds_only_new_days(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_rates(factory, settings, write(tmp_path / "a.json", nbp_answer([FRIDAY_RATE])))
    wider = write(tmp_path / "b.json", nbp_answer([FRIDAY_RATE, MONDAY_RATE]))
    result = load_rates(factory, settings, wider)
    assert (result.days, result.added, result.duplicate) == (2, 1, False)
    with factory() as session:
        assert len(session.scalars(select(ExchangeRate)).all()) == 2
        assert len(session.scalars(select(RateFile)).all()) == 2


@pytest.mark.parametrize(
    "changed",
    [
        nbp_rate("2030-01-04", "9.0009", "003/A/NBP/2030"),
        nbp_rate("2030-01-04", "9.0001", "099/A/NBP/2030"),
    ],
    ids=["other mid", "other table number"],
)
def test_r074i_a_day_already_loaded_with_another_rate_refuses_the_whole_file(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, changed: dict[str, str]
) -> None:
    """A loaded rate never changes: results already worked out from it must stay reproducible."""
    load_rates(factory, settings, write(tmp_path / "a.json", nbp_answer([FRIDAY_RATE])))
    conflicting = write(tmp_path / "b.json", nbp_answer([changed, MONDAY_RATE]))
    with pytest.raises(AppError) as caught:
        load_rates(factory, settings, conflicting)
    assert caught.value.code is ErrorCode.RATES_CONFLICT
    assert caught.value.params["day"] == "2030-01-04"
    with factory() as session:
        assert [rate.effective_date for rate in session.scalars(select(ExchangeRate))] == [FRIDAY]
        assert len(session.scalars(select(RateFile)).all()) == 1
    assert journal(factory)[-1] == ("rates.loaded", "failure", {"error_code": "E2034"})


def broken(text: str) -> bytes:
    return text.encode()


FRIDAY_ROW = '{"no":"003/A/NBP/2030","effectiveDate":"2030-01-04","mid":9.0001}'


@pytest.mark.parametrize(
    "answer",
    [
        broken("not json"),
        broken("[]"),
        broken('{"table":"B","currency":"euro","code":"EUR","rates":[' + FRIDAY_ROW + "]}"),
        broken('{"table":"A","currency":"euro","code":"eur","rates":[' + FRIDAY_ROW + "]}"),
        broken('{"table":"A","currency":"euro","code":"EUR","rates":[]}'),
        broken('{"table":"A","currency":"euro","code":"EUR"}'),
        nbp_answer([nbp_rate("2030-01-04", "9.1000001", "003/A/NBP/2030")]),
        nbp_answer([nbp_rate("2030-01-04", "0", "003/A/NBP/2030")]),
        nbp_answer([nbp_rate("2030-01-04", "-9.0001", "003/A/NBP/2030")]),
        nbp_answer([nbp_rate("2030-01-04", '"9.0001"', "003/A/NBP/2030")]),
        nbp_answer([nbp_rate("2030-01-04", "9.0001", "3/A/NBP/2030")]),
        nbp_answer([nbp_rate("04.01.2030", "9.0001", "003/A/NBP/2030")]),
        nbp_answer([MONDAY_RATE, FRIDAY_RATE]),
        nbp_answer([FRIDAY_RATE, FRIDAY_RATE]),
        nbp_answer([FRIDAY_RATE, nbp_rate("2030-01-07", "9.0002", "003/A/NBP/2030")]),
        broken(
            '{"table":"A","currency":"euro","code":"EUR","rates":'
            '[{"no":"003/A/NBP/2030","effectiveDate":"2030-01-04"}]}'
        ),
    ],
    ids=[
        "not json",
        "not an object",
        "table B",
        "lower-case code",
        "no rates",
        "rates missing",
        "seven decimals",
        "zero",
        "negative",
        "mid as text",
        "table number unpadded",
        "day not ISO",
        "days out of order",
        "day twice",
        "table number twice",
        "mid missing",
    ],
)
def test_r074i_anything_but_a_table_a_answer_is_refused_and_nothing_is_written(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, answer: bytes
) -> None:
    with pytest.raises(AppError) as caught:
        load_rates(factory, settings, write(tmp_path / "bad.json", answer))
    assert caught.value.code is ErrorCode.RATES_UNREADABLE
    with factory() as session:
        assert session.scalars(select(ExchangeRate)).all() == []
        assert session.scalars(select(RateFile)).all() == []
    assert journal(factory) == [("rates.loaded", "failure", {"error_code": "E2033"})]


def test_r074i_missing_file_is_explained_not_crashed(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    with pytest.raises(AppError) as caught:
        load_rates(factory, settings, tmp_path / "absent.json")
    assert caught.value.code is ErrorCode.RATES_UNREADABLE


# --- the rate for a sending day ------------------------------------------------------------


def test_r074i_day_with_a_table_takes_that_table(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    load_rates(factory, settings, weekend_file(tmp_path))
    with factory() as session:
        found = rate_for_day(session, "EUR", MONDAY)
    assert found is not None
    assert (found.day, found.effective_date, found.mid, found.table_no, found.match) == (
        MONDAY,
        MONDAY,
        Decimal("9.0002"),
        "004/A/NBP/2030",
        RateMatch.SAME_DAY,
    )


@pytest.mark.parametrize("day", [SATURDAY, SUNDAY])
def test_r074i_day_without_a_table_takes_the_last_table_before_it_and_says_so(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path, day: date
) -> None:
    """The loaded answer runs from Friday to Monday, so it proves NBP published nothing on the
    weekend; the owner's rule of 24.09.2026 then takes Friday's table, marked as such."""
    load_rates(factory, settings, weekend_file(tmp_path))
    with factory() as session:
        found = rate_for_day(session, "EUR", day)
    assert found is not None
    assert (found.day, found.effective_date, found.mid, found.table_no, found.match) == (
        day,
        FRIDAY,
        Decimal("9.0001"),
        "003/A/NBP/2030",
        RateMatch.EARLIER_TABLE,
    )


def test_r074i_day_after_the_last_loaded_table_has_no_rate(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Friday's table is loaded, but nothing shows whether Saturday had one: not loaded is not
    the same as not published, so Friday's rate is not stretched over it."""
    load_rates(factory, settings, write(tmp_path / "friday.json", nbp_answer([FRIDAY_RATE])))
    with factory() as session:
        assert rate_for_day(session, "EUR", SATURDAY) is None
        assert rate_for_day(session, "EUR", MONDAY) is None


def test_r074i_gap_between_two_answers_is_not_proven_empty(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    """Friday alone and Monday alone: neither answer covers the weekend."""
    load_rates(factory, settings, write(tmp_path / "fri.json", nbp_answer([FRIDAY_RATE])))
    load_rates(factory, settings, write(tmp_path / "mon.json", nbp_answer([MONDAY_RATE])))
    with factory() as session:
        assert rate_for_day(session, "EUR", SATURDAY) is None
        found = rate_for_day(session, "EUR", MONDAY)
    assert found is not None and found.match is RateMatch.SAME_DAY


def test_r074i_day_before_the_first_table_other_currency_or_nothing_loaded_has_no_rate(
    factory: sessionmaker[Session], settings: Settings, tmp_path: Path
) -> None:
    with factory() as session:
        assert rate_for_day(session, "EUR", FRIDAY) is None
    load_rates(factory, settings, weekend_file(tmp_path))
    with factory() as session:
        assert rate_for_day(session, "EUR", date(2030, 1, 3)) is None
        assert rate_for_day(session, "USD", FRIDAY) is None


# --- fetching from NBP ---------------------------------------------------------------------


def serving(answer: bytes, asked: list[str]) -> Callable[[str], bytes]:
    def download(url: str) -> bytes:
        asked.append(url)
        return answer

    return download


def test_r074i_fetch_asks_nbp_for_the_period_saves_the_answer_as_is_and_loads_it(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    answer = nbp_answer([FRIDAY_RATE, MONDAY_RATE])
    asked: list[str] = []
    saved, result = fetch_rates(
        factory, settings, "EUR", FRIDAY, MONDAY, today=MONDAY, download=serving(answer, asked)
    )
    assert asked == [
        "https://api.nbp.pl/api/exchangerates/rates/a/eur/2030-01-04/2030-01-07/?format=json"
    ]
    assert saved.parent == settings.rates_dir
    assert saved.name.startswith("nbp_a_eur_2030-01-04_2030-01-07_")
    assert saved.suffix == ".json"
    assert saved.read_bytes() == answer
    assert (result.added, result.first_day, result.last_day) == (2, FRIDAY, MONDAY)
    with factory() as session:
        assert session.get_one(RateFile, result.file_id).source_name == saved.name


@pytest.mark.parametrize(
    ("start", "end", "today"),
    [
        (MONDAY, FRIDAY, MONDAY),
        (FRIDAY, MONDAY, SUNDAY),
    ],
    ids=["start after end", "end after today"],
)
def test_r074i_fetch_refuses_an_impossible_period_without_asking_nbp(
    factory: sessionmaker[Session], settings: Settings, start: date, end: date, today: date
) -> None:
    asked: list[str] = []
    with pytest.raises(AppError) as caught:
        fetch_rates(factory, settings, "EUR", start, end, today=today, download=serving(b"", asked))
    assert caught.value.code is ErrorCode.RATES_PERIOD_INVALID
    assert asked == []
    assert not settings.rates_dir.exists() or list(settings.rates_dir.iterdir()) == []


def test_r074i_fetched_answer_that_does_not_load_is_not_kept(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    with pytest.raises(AppError) as caught:
        fetch_rates(
            factory, settings, "EUR", FRIDAY, MONDAY, today=MONDAY, download=serving(b"<html>", [])
        )
    assert caught.value.code is ErrorCode.RATES_UNREADABLE
    assert list(settings.rates_dir.glob("*.json")) == []


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_r074i_download_returns_the_body_of_the_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rates, "urlopen", lambda url, timeout: FakeResponse(b"{}"))
    assert rates.download_nbp("https://api.nbp.pl/x") == b"{}"


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (HTTPError("u", 404, "Not Found", {}, None), ErrorCode.RATES_NOT_PUBLISHED),  # type: ignore[arg-type]
        (HTTPError("u", 400, "Bad Request", {}, None), ErrorCode.RATES_FETCH_FAILED),  # type: ignore[arg-type]
        (URLError("offline"), ErrorCode.RATES_FETCH_FAILED),
        (TimeoutError(), ErrorCode.RATES_FETCH_FAILED),
    ],
    ids=["no tables in the period", "refused", "no network", "timeout"],
)
def test_r074i_download_failures_are_explained(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, code: ErrorCode
) -> None:
    def fail(url: str, timeout: float) -> FakeResponse:
        raise failure

    monkeypatch.setattr(rates, "urlopen", fail)
    with pytest.raises(AppError) as caught:
        rates.download_nbp("https://api.nbp.pl/x")
    assert caught.value.code is code


def test_r074i_fetch_failure_is_journaled(
    factory: sessionmaker[Session], settings: Settings
) -> None:
    def offline(url: str) -> bytes:
        raise AppError(ErrorCode.RATES_FETCH_FAILED)

    with pytest.raises(AppError):
        fetch_rates(factory, settings, "EUR", FRIDAY, MONDAY, today=MONDAY, download=offline)
    assert journal(factory) == [("rates.loaded", "failure", {"error_code": "E2035"})]


# --- command line --------------------------------------------------------------------------


def test_cli_loads_and_lists_saved_answers(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def run(*argv: str) -> int:
        return rates_cli.main(list(argv), settings=settings, configure_logs=False)

    assert run("list") == 0
    assert "Курсов пока нет" in capsys.readouterr().out
    path = weekend_file(tmp_path)
    assert run("load", str(path)) == 0
    out = capsys.readouterr().out
    assert "2030-01-04" in out and "2030-01-07" in out and "EUR" in out
    assert run("load", str(path)) == 0
    assert "уже загружен" in capsys.readouterr().out
    assert run("list") == 0
    listed = capsys.readouterr().out
    # The list names the kept copy in the rates folder: that is where the evidence lies.
    assert "nbp_a_eur_2030-01-04_2030-01-07_" in listed and "EUR" in listed


def test_cli_explains_a_refused_file_and_fails(
    settings: Settings, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write(tmp_path / "bad.json", b"not json")
    assert rates_cli.main(["load", str(path)], settings=settings, configure_logs=False) == 1
    out = capsys.readouterr().out
    assert "НБП" in out


def test_r074i_answer_file_is_json_the_browser_shows(tmp_path: Path) -> None:
    """The builder writes what the API sends: a plain JSON object. Guards the fixtures above."""
    parsed = json.loads(nbp_answer([FRIDAY_RATE]))
    assert parsed["rates"][0] == {
        "no": "003/A/NBP/2030",
        "effectiveDate": "2030-01-04",
        "mid": 9.0001,
    }
