"""NBP exchange rates by day: loading saved API answers, fetching them, and the rate for a
sending day (R074i, R008).

An amount in EUR is converted at the mid rate of NBP table A published on the sending day
itself: on the August invoice that reproduces every EUR-based line to the grosz, while the table
of the day before reproduces none (docs/DECISIONS.md, 24.09.2026). A day without a table
(Saturday, holiday) takes the last table before it, by the owner's interim rule of the same day,
and the result says so. The fallback applies only where a loaded answer spans the day and so
proves NBP published nothing on it; a day merely not loaded has no rate (R080).

Loaded rates never change: a result worked out from one must stay reproducible. The analysis
never goes online; rates arrive only through the explicit fetch or load command.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.audit.journal import Actor
from app.modules.logistics_audit.audit import AuditAction, Outcome
from app.modules.logistics_audit.audit import record as audit_record
from app.modules.logistics_audit.config import Settings
from app.modules.logistics_audit.db import session_scope
from app.modules.logistics_audit.errors import AppError, ErrorCode
from app.modules.logistics_audit.importers import nbp_rates
from app.modules.logistics_audit.models import ExchangeRate, RateFile

logger = logging.getLogger(__name__)

OBJECT_TYPE = "rate_file"
API = "https://api.nbp.pl/api/exchangerates/rates/a/{code}/{start}/{end}/?format=json"
TIMEOUT_SECONDS = 20.0
NOT_FOUND = 404


class RateMatch(StrEnum):
    # NBP published a table on the day itself.
    SAME_DAY = "same_day"
    # No table that day; the last table before it was taken (owner's interim rule, 24.09.2026).
    EARLIER_TABLE = "earlier_table"


@dataclass(frozen=True)
class RatesLoadResult:
    file_id: int
    currency: str
    first_day: date
    last_day: date
    # Tables in the file, and how many of them were new to the database.
    days: int
    added: int
    # The same file was loaded before; nothing new was written.
    duplicate: bool


@dataclass(frozen=True)
class RateOnDay:
    """The rate for ``day``, and which NBP table it comes from."""

    currency: str
    day: date
    effective_date: date
    mid: Decimal
    table_no: str
    match: RateMatch
    rate_id: int


@dataclass(frozen=True)
class RateFileSummary:
    file_id: int
    currency: str
    first_day: date
    last_day: date
    source_name: str


def load_rates(factory: sessionmaker[Session], settings: Settings, source: Path) -> RatesLoadResult:
    """Load a saved NBP answer, or raise AppError with nothing written but the journal."""
    actor = settings.actor
    try:
        try:
            parsed = nbp_rates.parse_rates(source, settings)
        except OSError as exc:
            raise AppError(ErrorCode.RATES_UNREADABLE, name=source.name, field="file") from exc
        return _persist(factory, settings, parsed, source, actor)
    except AppError as error:
        _journal_refusal(factory, actor, error)
        raise


def download_nbp(url: str) -> bytes:
    """The body of an NBP Web API answer. 404 is NBP's "no data": no table in the period."""
    try:
        with urlopen(url, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https URL
            body: bytes = response.read()
            return body
    except HTTPError as exc:
        # The error answer is closed like any answer.
        exc.close()
        if exc.code == NOT_FOUND:
            raise AppError(ErrorCode.RATES_NOT_PUBLISHED) from exc
        logger.warning("rates.fetch_failed", extra={"error_code": ErrorCode.RATES_FETCH_FAILED})
        raise AppError(ErrorCode.RATES_FETCH_FAILED) from exc
    # URLError and timeouts are OSErrors too: no network, refused connection, no answer.
    except OSError as exc:
        logger.warning("rates.fetch_failed", extra={"error_code": ErrorCode.RATES_FETCH_FAILED})
        raise AppError(ErrorCode.RATES_FETCH_FAILED) from exc


def fetch_rates(
    factory: sessionmaker[Session],
    settings: Settings,
    currency: str,
    start: date,
    end: date,
    *,
    today: date | None = None,
    download: Callable[[str], bytes] = download_nbp,
) -> tuple[Path, RatesLoadResult]:
    """Ask NBP for table A of ``currency`` over a period, save the answer as sent and load it.

    The saved file is the evidence a rate came from; an answer that does not load is not kept.
    """
    today = today or date.today()
    try:
        if start > end or end > today:
            raise AppError(
                ErrorCode.RATES_PERIOD_INVALID,
                start=start.isoformat(),
                end=end.isoformat(),
                today=today.isoformat(),
            )
        code = currency.lower()
        answer = download(API.format(code=code, start=start.isoformat(), end=end.isoformat()))
        # Refused before it is saved: only an answer that loads becomes evidence.
        nbp_rates.parse_answer(answer, "NBP")
    except AppError as error:
        _journal_refusal(factory, settings.actor, error)
        raise
    settings.rates_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    saved = settings.rates_dir / f"nbp_a_{code}_{start.isoformat()}_{end.isoformat()}_{stamp}.json"
    # Exclusive creation: a saved answer is never overwritten.
    with saved.open("xb") as handle:
        handle.write(answer)
    try:
        return saved, load_rates(factory, settings, saved)
    except AppError:
        saved.unlink()
        raise


def rate_for_day(session: Session, currency: str, day: date) -> RateOnDay | None:
    """The rate to convert ``currency`` on ``day``, or None when no loaded answer settles it."""
    exact = session.scalars(
        select(ExchangeRate)
        .where(ExchangeRate.currency == currency)
        .where(ExchangeRate.effective_date == day)
    ).first()
    if exact is not None:
        return _on_day(exact, day, RateMatch.SAME_DAY)
    # An answer whose tables run from before the day to after it lists every table NBP
    # published in between, so it proves the day had none.
    spanning = session.scalars(
        select(RateFile.id)
        .where(RateFile.currency == currency)
        .where(RateFile.first_day < day)
        .where(RateFile.last_day > day)
        .limit(1)
    ).first()
    if spanning is None:
        return None
    earlier = session.scalars(
        select(ExchangeRate)
        .where(ExchangeRate.currency == currency)
        .where(ExchangeRate.effective_date < day)
        .order_by(ExchangeRate.effective_date.desc())
        .limit(1)
    ).first()
    if earlier is None:
        return None
    return _on_day(earlier, day, RateMatch.EARLIER_TABLE)


def list_rate_files(factory: sessionmaker[Session]) -> list[RateFileSummary]:
    with factory() as session:
        return [
            RateFileSummary(
                file_id=item.id,
                currency=item.currency,
                first_day=item.first_day,
                last_day=item.last_day,
                source_name=item.source_name,
            )
            for item in session.scalars(select(RateFile).order_by(RateFile.id))
        ]


def _on_day(rate: ExchangeRate, day: date, match: RateMatch) -> RateOnDay:
    return RateOnDay(
        currency=rate.currency,
        day=day,
        effective_date=rate.effective_date,
        mid=rate.mid,
        table_no=rate.table_no,
        match=match,
        rate_id=rate.id,
    )


def _persist(
    factory: sessionmaker[Session],
    settings: Settings,
    parsed: nbp_rates.ParsedRates,
    source: Path,
    actor: Actor,
) -> RatesLoadResult:
    copied: Path | None = None
    try:
        with session_scope(factory) as session:
            same_file = session.scalars(
                select(RateFile).where(RateFile.sha256 == parsed.sha256)
            ).first()
            if same_file is not None:
                return _result(parsed, same_file, 0, True)
            known = {
                rate.effective_date: rate
                for rate in session.scalars(
                    select(ExchangeRate)
                    .where(ExchangeRate.currency == parsed.currency)
                    .where(ExchangeRate.effective_date >= parsed.first_day)
                    .where(ExchangeRate.effective_date <= parsed.last_day)
                )
            }
            fresh = []
            for rate in parsed.rates:
                stored = known.get(rate.day)
                if stored is None:
                    fresh.append(rate)
                elif (stored.mid, stored.table_no) != (rate.mid, rate.table_no):
                    raise AppError(
                        ErrorCode.RATES_CONFLICT,
                        currency=parsed.currency,
                        day=rate.day.isoformat(),
                    )
            kept, created = _keep_evidence(settings, parsed, source)
            if created:
                copied = kept
            file = RateFile(
                table=nbp_rates.TABLE,
                currency=parsed.currency,
                first_day=parsed.first_day,
                last_day=parsed.last_day,
                source_name=kept.name,
                sha256=parsed.sha256,
            )
            session.add(file)
            session.flush()
            session.add_all(
                ExchangeRate(
                    currency=parsed.currency,
                    effective_date=rate.day,
                    mid=rate.mid,
                    table_no=rate.table_no,
                    rate_file_id=file.id,
                )
                for rate in fresh
            )
            audit_record(
                session,
                AuditAction.RATES_LOADED,
                Outcome.SUCCESS,
                actor,
                object_type=OBJECT_TYPE,
                object_id=str(file.id),
                details={"rows": len(parsed.rates), "imported": len(fresh)},
            )
            return _result(parsed, file, len(fresh), False)
    except BaseException:
        # Nothing was stored, the commit included: a copy made for it would be evidence of
        # nothing.
        if copied is not None:
            copied.unlink(missing_ok=True)
        raise


def _keep_evidence(
    settings: Settings, parsed: nbp_rates.ParsedRates, source: Path
) -> tuple[Path, bool]:
    """The saved answer inside the rates folder, and whether a copy was made for it.

    A rate in use keeps its evidence even if the original is moved or deleted: an answer from
    elsewhere is copied byte for byte under a name made from its content, never the name it came
    with (R034). An answer already in the folder, as ``fetch`` saves it, is kept where it is.
    """
    folder = settings.rates_dir
    folder.mkdir(parents=True, exist_ok=True)
    if source.resolve().parent == folder.resolve():
        return source, False
    stem = (
        f"nbp_{nbp_rates.TABLE.lower()}_{parsed.currency.lower()}_"
        f"{parsed.first_day.isoformat()}_{parsed.last_day.isoformat()}_"
    )
    for name in (f"{stem}{parsed.sha256[:12]}.json", f"{stem}{parsed.sha256}.json"):
        kept = folder / name
        if kept.exists():
            if kept.read_bytes() == parsed.content:
                return kept, False
            continue
        # Exclusive creation: a saved answer is never overwritten.
        with kept.open("xb") as handle:
            handle.write(parsed.content)
        return kept, True
    raise FileExistsError(kept)


def _result(
    parsed: nbp_rates.ParsedRates, file: RateFile, added: int, duplicate: bool
) -> RatesLoadResult:
    return RatesLoadResult(
        file_id=file.id,
        currency=file.currency,
        first_day=file.first_day,
        last_day=file.last_day,
        days=len(parsed.rates),
        added=added,
        duplicate=duplicate,
    )


def _journal_refusal(factory: sessionmaker[Session], actor: Actor, error: AppError) -> None:
    with session_scope(factory) as session:
        audit_record(
            session,
            AuditAction.RATES_LOADED,
            Outcome.REJECTED,
            actor,
            object_type=OBJECT_TYPE,
            details={"error_code": error.code.value},
        )
    logger.warning("rates.loaded.rejected", extra={"error_code": error.code.value})
