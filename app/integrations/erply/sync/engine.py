"""Running one data set: journal, page-by-page commits, resume after a failure, freshness
(ERP-08, ERP-09, D-53, ARCHITECTURE §6).

A run is a ``sync_run`` row. The work commits page by page in its own short transactions, so a
long load (24 months of sales) never holds one transaction and a failure keeps what was done:
the cursor of the failed run says where it stopped, and the next run of the same data set and mode
starts there ("only the failed step or page is repeated"). A record that cannot be normalised is
written to ``sync_error`` with its key and a code and skipped; the page goes on.

A run that ends without error counts as successful also when nothing changed (D-53): freshness is
measured from the last successful run, not from the last change.
"""

import hashlib
import json
import logging
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Integer, cast, delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import DBAPIError, StatementError
from sqlalchemy.orm import Session, sessionmaker

from app.core.credentials import service as credentials
from app.core.credentials.service import lock as credential_lock
from app.core.db import session_scope
from app.core.errors import AppError, ErrorCode
from app.core.types import utc_now
from app.integrations.erply.allowlist import BadValue, pick
from app.integrations.erply.client import ErplyClient
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.models import (
    AccountState,
    DatasetFreshness,
    PendingChange,
    RawRecord,
    SyncError,
    SyncRun,
)

logger = logging.getLogger(__name__)

MODES = ("full", "incremental")
INTEGRATION = "erply"
# Upper bound of pages of one request: 24 months of documents fit in far fewer (review WP4).
MAX_PAGES = 10_000
# Counters that mean data was written: a run whose counters show only attempts (a missing count
# of zero, an empty warehouse list) binds no account (review WP4).
WRITTEN_COUNTS = ("records", "rows", "documents", "changed", "checked")


def record_label(value: Any) -> str:
    """The key of a record in the error journal: its number, or a fixed label. A damaged id may
    carry anything, personal data included; it is never copied (review WP4, D-19)."""
    text = str(value) if isinstance(value, int | str) and not isinstance(value, bool) else ""
    if re.fullmatch(r"-?[0-9]{1,20}", text):
        return text
    return "unreadable"


def _dedup_key(value: Any) -> int | None:
    """A record id as the record handlers read it - a positive whole number - or None for
    anything else (unreadable; the record's handler journals it, ERP-09). "3" and 3 are one id;
    no other value is ever kept (review WP4)."""
    if isinstance(value, bool) or not isinstance(value, int | str) or len(str(value)) > 24:
        return None
    try:
        number = int(str(value))  # the same reading as allowlist.integer (" 3 " is 3)
    except ValueError:
        return None
    return number if 0 < number < 10**18 else None


def _stated(value: Any) -> int:
    """A count Erply states, or E3013 when it is not a number."""
    try:
        return int(str(value))
    except ValueError:
        raise AppError(ErplyError.INCOMPLETE_ANSWER) from None


def page_dicts(answer: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The records of a page that are records at all; the page is judged by ``check_page``."""
    records = answer.get("records")
    if not isinstance(records, list):
        return []
    return [r for r in records if isinstance(r, dict)]


def check_page(answer: Mapping[str, Any]) -> list[dict[str, Any]]:
    """A page is acceptable only as a list of records matching ``recordsInResponse`` when
    stated, with no file link instead of records; otherwise E3013."""
    records = answer.get("records")
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise AppError(ErplyError.INCOMPLETE_ANSWER)
    if any("reportLink" in record for record in records):
        raise AppError(ErplyError.INCOMPLETE_ANSWER)
    if "recordsInResponse" in answer["status"]:
        if _stated(answer["status"]["recordsInResponse"]) != len(records):
            raise AppError(ErplyError.INCOMPLETE_ANSWER)
    return records


def complete_records(answer: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The records of a complete answer, or E3013. A conclusion about what Erply does not have
    (a zero, a deleted document) is drawn only from such an answer: a list of records, every
    element a record, no file link instead of records and, when Erply states a total, exactly
    that many (review WP4)."""
    records = answer.get("records")
    if not isinstance(records, list) or not all(isinstance(r, dict) for r in records):
        raise AppError(ErplyError.INCOMPLETE_ANSWER)
    if any("reportLink" in record for record in records):
        raise AppError(ErplyError.INCOMPLETE_ANSWER)
    for stated_field in ("recordsTotal", "recordsInResponse"):
        if stated_field not in answer["status"]:
            continue
        stated_value = answer["status"][stated_field]
        if stated_value is None:
            raise AppError(ErplyError.INCOMPLETE_ANSWER)
        try:
            stated = int(str(stated_value))
        except ValueError:
            raise AppError(ErplyError.INCOMPLETE_ANSWER) from None
        if stated != len(records):
            raise AppError(ErplyError.INCOMPLETE_ANSWER)
    return records


@dataclass
class RunState:
    """What a data set's work sees of its run."""

    factory: sessionmaker[Session]
    client: ErplyClient
    run_id: int
    dataset: str
    mode: str
    # Erply's requestUnixTime of the last successful run: the start of an incremental run.
    since: int | None
    cursor: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    step: str | None = None
    # Options of the job (a window in days for a reconciliation run).
    options: Mapping[str, Any] = field(default_factory=dict)
    # False for a run that did not read every change since ``since`` (a windowed reconciliation):
    # the next incremental run must still start from the old mark (review WP4).
    advance_since: bool = True
    # Counters of the record being handled: kept only if its savepoint survives (review WP4).
    _pending: dict[str, int] | None = None
    # The resumable progress the current work belongs to (a step flag, a window, an item of a
    # list): a conclusion drawn there names it, so a resumed run does that work again when the
    # conclusion was dropped with its failed run (review WP4).
    units: tuple[str, ...] = ()
    # A record of this run had an id that could not be read: its absence-based conclusions
    # (missing products) are not drawn (review WP4).
    ids_unknown: bool = False

    def count(self, name: str, by: int = 1) -> None:
        target = self._pending if self._pending is not None else self.counts
        target[name] = target.get(name, 0) + by

    def set_step(self, name: str) -> None:
        self.step = name[:64]

    def save(self, db: Session) -> None:
        """Keep progress in the transaction of the page just done."""
        run = db.get(SyncRun, self.run_id)
        assert run is not None
        run.cursor = dict(self.cursor)
        run.counts = dict(self.counts)
        run.step = self.step

    def record_error(self, db: Session, key: str, code: str) -> None:
        db.add(
            SyncError(
                sync_run_id=self.run_id,
                step=self.step or "-",
                record_key=record_label(key),
                code=code[:32],
            )
        )
        self.count("errors")

    def keep_raw(self, db: Session, dataset: str, key: str, record: Mapping[str, Any]) -> None:
        payload = pick(dataset, record)
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        statement = pg_insert(RawRecord).values(
            dataset=dataset,
            source_key=key,
            payload=payload,
            payload_hash=digest,
            fetched_at=utc_now(),
            sync_run_id=self.run_id,
        )
        db.execute(
            statement.on_conflict_do_update(
                index_elements=[RawRecord.dataset, RawRecord.source_key],
                set_={
                    "payload": statement.excluded.payload,
                    "payload_hash": statement.excluded.payload_hash,
                    "fetched_at": statement.excluded.fetched_at,
                    "sync_run_id": statement.excluded.sync_run_id,
                },
            )
        )

    def pages(
        self, request: str, parameters: Mapping[str, Any], page_size: int, key: str
    ) -> Iterator[list[dict[str, Any]]]:
        """Pages of a paged request, always from page 1; the reading is complete or the run
        fails (E3013). A failed run resumes at the start of its step or window, never in the
        middle of a reading (review WP4, owner's decision 01.12.2026).

        Each page goes to the caller first (records stored, bad ones journalled; conclusions
        about absence wait for the run's success), then it is judged: a list of records
        matching ``recordsInResponse``; every ``recordsTotal`` Erply states must be the same
        number (``null`` or a different one is E3013); a page bringing no new id is E3013 (ids
        repeated in any order). The reading ends only at a short or empty page, and then the
        stated total must equal the unique ids read plus the records whose id is unreadable."""
        page = 1
        seen: set[int] = set()
        unreadable = 0
        stated: int | None = None
        while True:
            answer = self.client.read(
                request, recordsOnPage=page_size, pageNo=page, **dict(parameters)
            )
            self.note_request_time(answer)
            given = page_dicts(answer)
            if given:
                yield given
            records = check_page(answer)
            keys = [_dedup_key(r.get(key)) for r in records]
            new = {k for k in keys if k is not None and k not in seen}
            bad = sum(1 for k in keys if k is None)
            if bad:
                self.ids_unknown = True
            if "recordsTotal" in answer["status"]:
                total = _stated(answer["status"]["recordsTotal"])
                if stated is not None and total != stated:
                    raise AppError(ErplyError.INCOMPLETE_ANSWER)
                stated = total
            if records and not new and (not bad or len(records) == page_size):
                # A page with nothing new - any full one, or a short one of readable ids only:
                # Erply repeats itself and the rest is unknown.
                raise AppError(ErplyError.INCOMPLETE_ANSWER)
            seen.update(new)
            unreadable += bad
            if len(records) < page_size:
                if stated is not None and stated != len(seen) + unreadable:
                    raise AppError(ErplyError.INCOMPLETE_ANSWER)
                return
            if page >= MAX_PAGES:
                # A safety net: no request of this integration has that many pages.
                raise AppError(ErplyError.INCOMPLETE_ANSWER)
            page += 1

    def defer(self, db: Session, kind: str, target: str, ids: list[int]) -> None:
        """A conclusion about absence, applied only when the run succeeds (review WP4). The
        progress it belongs to is noted in the cursor of the same transaction."""
        db.add(PendingChange(sync_run_id=self.run_id, kind=kind, target=target, ids=ids))
        concluded = list(self.cursor.get("concluded", []))
        for unit in self.units:
            if unit not in concluded:
                concluded.append(unit)
        self.cursor["concluded"] = concluded

    def note_request_time(self, answer: Mapping[str, Any]) -> None:
        """The earliest Erply time of this run's requests: the next run starts there."""
        value = answer.get("status", {}).get("requestUnixTime")
        if isinstance(value, int) and value > 0:
            known = self.cursor.get("request_time")
            if not isinstance(known, int) or value < known:
                self.cursor["request_time"] = value


Work = Callable[[RunState], None]


def handle(state: RunState, db: Session, key: str, action: Callable[[], None]) -> None:
    """One record: a bad value is journalled and skipped (ERP-09). Its counters count only if
    its savepoint survived; a rolled-back record counts only as an error (review WP4)."""
    state._pending = {}
    try:
        with db.begin_nested():
            action()
    except (ValueError, TypeError, StatementError) as exc:
        state._pending = None  # the record's own counters went with its savepoint
        if isinstance(exc, BadValue):
            state.record_error(db, key, f"bad:{exc.field}")
        elif isinstance(exc, StatementError) and (
            # A value the column type refuses (StrictNumeric: too many digits) is a bad record;
            # a database failure is not, and goes on up.
            isinstance(exc, DBAPIError) or not isinstance(exc.orig, (ValueError, TypeError))
        ):
            raise
        else:
            state.record_error(db, key, "bad_value")
        return
    except BaseException:
        state._pending = None  # any other failure ends the page; no counters linger
        raise
    pending, state._pending = state._pending, None
    for name, by in pending.items():
        state.counts[name] = state.counts.get(name, 0) + by


def quota_until(db: Session, account: str) -> datetime | None:
    state = db.get(AccountState, account)
    return state.quota_until if state is not None else None


def _note_quota(db: Session, account: str, now: datetime) -> None:
    """Erply's hourly quota was hit now: nothing for the account until the next full hour."""
    until = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    state = db.get(AccountState, account, with_for_update=True)
    if state is None:
        db.add(AccountState(account=account, quota_until=until))
    elif state.quota_until is None or state.quota_until < until:
        state.quota_until = until


def run(
    factory: sessionmaker[Session],
    client: ErplyClient,
    dataset: str,
    mode: str,
    work: Work,
    options: Mapping[str, Any] | None = None,
) -> int:
    """Run ``work`` for ``dataset``; the run id. A failure is journalled and raised again."""
    if mode not in MODES:
        raise ValueError(mode)
    now = utc_now()
    wanted = {k: v for k, v in sorted((options or {}).items())}
    try:
        run_id, since, cursor = _start(factory, client, dataset, mode, wanted, now)
    except AppError as exc:
        # Refused before anything was sent: shown like a failed run (review WP4).
        record_failure(factory, dataset, exc.code.value)
        raise
    days = wanted.get("window_days")
    state = RunState(
        factory,
        client,
        run_id,
        dataset,
        mode,
        since,
        cursor=cursor,
        options=dict(wanted),
        # A run over a window of dates reads no changes before it and no deletion log: the next
        # incremental run starts from the old mark, decided by the run's own options.
        advance_since=not (isinstance(days, int) and days > 0),
    )
    try:
        work(state)
    except Exception as exc:
        code = exc.code.value if isinstance(exc, AppError) else ErrorCode.INTERNAL.value
        if not isinstance(exc, AppError):
            logger.error("erply.sync_failed", extra={"error_type": type(exc).__name__})
        _finish(factory, state, "failed", code)
        raise
    _finish(factory, state, "succeeded", None)
    return run_id


def _start(
    factory: sessionmaker[Session],
    client: ErplyClient,
    dataset: str,
    mode: str,
    wanted: dict[str, Any],
    now: datetime,
) -> tuple[int, int | None, dict[str, Any]]:
    """Open a run: checks under the credentials lock, close abandoned runs, pick the cursor."""
    with session_scope(factory) as db:
        # The same lock as a change of credentials: a run starts only with the account of the
        # working credentials, and a change of account sees every run that started (review WP4).
        credential_lock(db, INTEGRATION)
        working = credentials.active(db, INTEGRATION)
        if working is None or working.account != client.account:
            raise AppError(ErplyError.ACCOUNT_CHANGE_REFUSED)
        paused = quota_until(db, client.account)
        if paused is not None and paused > now:
            # The quota belongs to the account: a queued job sends nothing until it is over.
            raise AppError(ErplyError.QUOTA_EXCEEDED)
        fresh = db.get(DatasetFreshness, dataset, with_for_update=True)
        if fresh is None:
            fresh = DatasetFreshness(dataset=dataset)
            db.add(fresh)
        if fresh.account != client.account:
            # Marks of another account, or of no confirmed owner (kept from before migration
            # 0012), say nothing about this one: its first run loads in full (review WP4). The
            # change of account itself is allowed only without stored data.
            fresh.erply_since = None
            fresh.last_full_at = None
            fresh.last_success_at = None
        fresh.account = client.account
        if fresh.last_full_at is None and "window_days" in wanted:
            # A reconciliation queued before the marks were reset (another account): without a
            # full load of this account there is nothing to reconcile, so it loads in full.
            del wanted["window_days"]
        fresh.last_attempt_at = now
        running = db.scalars(
            select(SyncRun)
            .where(SyncRun.dataset == dataset, SyncRun.status == "running")
            .with_for_update()
        ).all()
        for left in running:
            # One job of a type runs at a time (the worker's lock), so a run still "running"
            # here was left by a stopped worker: close it; its committed pages are resumed.
            left.status = "failed"
            left.error_code = ErrorCode.JOB_ABANDONED.value
            left.finished_at = now
        db.flush()
        # Resume the latest unfinished run of the same mode and options, even when a run of
        # another mode came in between (a nightly run after a stopped incremental one).
        previous = db.scalars(
            select(SyncRun)
            .where(
                SyncRun.dataset == dataset,
                SyncRun.mode == mode,
                # The progress of another account's run is not this account's (review WP4).
                SyncRun.account == client.account,
            )
            .order_by(SyncRun.id.desc())
            .limit(1)
        ).first()
        cursor: dict[str, Any] = {}
        if (
            previous is not None
            and previous.status == "failed"
            and previous.cursor
            and previous.cursor.get("options", {}) == wanted
        ):
            # The cursor in the database holds only committed progress: the steps and windows
            # already done. Conclusions about absence are not carried over (review WP4): the
            # progress that drew them is undone, so this run draws them again.
            cursor = _rewind(dict(previous.cursor))
        since = fresh.erply_since if mode == "incremental" else None
        if "since" in cursor:
            since = cursor["since"]
        cursor["since"] = since
        cursor["options"] = wanted
        record = SyncRun(
            dataset=dataset,
            mode=mode,
            status="running",
            started_at=now,
            cursor=cursor,
            counts={},
            account=client.account,
        )
        db.add(record)
        db.flush()
        run_id = record.id
        # Conclusions of runs that did not succeed never hold: their run never finished.
        db.execute(
            delete(PendingChange).where(
                PendingChange.sync_run_id.in_(
                    select(SyncRun.id).where(
                        SyncRun.dataset == dataset, SyncRun.status != "succeeded"
                    )
                )
            )
        )
    return run_id, since, cursor


def _finish(factory: sessionmaker[Session], state: RunState, status: str, code: str | None) -> None:
    now = utc_now()
    with session_scope(factory) as db:
        record = db.get(SyncRun, state.run_id)
        assert record is not None
        record.status = status
        record.finished_at = now
        record.error_code = code
        record.step = state.step
        if status == "succeeded":
            record.counts = dict(state.counts)
            record.cursor = {}
        # A failed run keeps the cursor and counts of its last committed page, as the database
        # has them: progress held only in memory was never saved and must be read again.
        fresh = db.get(DatasetFreshness, state.dataset, with_for_update=True)
        assert fresh is not None
        fresh.last_status = status
        fresh.last_error_code = code
        fresh.last_finished_at = now
        if status != "succeeded":
            db.execute(delete(PendingChange).where(PendingChange.sync_run_id == state.run_id))
        if code == ErplyError.QUOTA_EXCEEDED.value:
            _note_quota(db, state.client.account, now)
        if status == "succeeded":
            _apply_pending(db, state, now)
            fresh.last_success_at = now
            request_time = state.cursor.get("request_time")
            if isinstance(request_time, int) and state.advance_since:
                fresh.erply_since = request_time
            if state.mode == "full":
                fresh.last_full_at = now


def record_failure(
    factory: sessionmaker[Session], dataset: str, code: str, now: datetime | None = None
) -> None:
    """A run that could not start (no key, no rights mark, quota pause): the attempt and its
    code are shown like any failed run, so the page and the schedule see it (review WP4)."""
    now = now or utc_now()
    with session_scope(factory) as db:
        fresh = db.get(DatasetFreshness, dataset, with_for_update=True)
        if fresh is None:
            fresh = DatasetFreshness(dataset=dataset)
            db.add(fresh)
        fresh.last_attempt_at = now
        fresh.last_finished_at = now
        fresh.last_status = "failed"
        fresh.last_error_code = code


def bound_account(db: Session) -> str | None:
    """The Erply account the stored data came from: the account of the latest run that is
    running or committed at least one page (a first attempt that failed before writing
    anything binds nothing). Called under the credentials lock by a change of credentials."""
    written = or_(
        *(
            func.coalesce(cast(SyncRun.counts[name].astext, Integer), 0) > 0
            for name in WRITTEN_COUNTS
        )
    )
    found = db.scalar(
        select(SyncRun.account)
        .where(SyncRun.account.is_not(None), or_(SyncRun.status == "running", written))
        .order_by(SyncRun.id.desc())
        .limit(1)
    )
    return str(found) if found is not None else None


def _targets() -> dict[str, Any]:
    from app.catalog.models import (
        Brand,
        Product,
        ProductCategory,
        ProductGroup,
        Supplier,
        Warehouse,
    )
    from app.integrations.erply.models import PurchaseLine, SalesLine

    return {
        "sales": SalesLine,
        "purchases": PurchaseLine,
        "warehouses": Warehouse,
        "brands": Brand,
        "product_groups": ProductGroup,
        "product_categories": ProductCategory,
        "suppliers": Supplier,
        "products": Product,
    }


def _apply_pending(db: Session, state: RunState, now: datetime) -> None:
    """Apply the run's conclusions about absence, in the transaction of its success."""
    targets = _targets()
    latest_rows: dict[int, int] = {}
    for change_id, change_ids in db.execute(
        select(PendingChange.id, PendingChange.ids)
        .where(PendingChange.sync_run_id == state.run_id, PendingChange.kind == "document_rows")
        .order_by(PendingChange.id)
    ):
        latest_rows[int(change_ids[0])] = int(change_id)
    for change in db.scalars(
        select(PendingChange)
        .where(PendingChange.sync_run_id == state.run_id)
        .order_by(PendingChange.id)
    ):
        model = targets[change.target]
        ids = [int(i) for i in change.ids]
        if change.kind == "remove_documents":
            if ids:
                result = db.execute(
                    update(model)
                    .where(model.document_id.in_(ids), model.removed_at.is_(None))
                    .values(removed_at=now)
                )
                state.count("removed_rows", int(getattr(result, "rowcount", 0) or 0))
        elif change.kind == "document_rows":
            # ids = [document id, stable row ids it still has]; only the document's latest
            # reading in the run counts (a later one may bring a row back).
            document_id, kept = ids[0], ids[1:]
            if latest_rows.get(document_id) != change.id:
                continue
            query = update(model).where(
                model.source_system == "erply",
                model.document_id == document_id,
                model.removed_at.is_(None),
            )
            if kept:
                query = query.where(model.stable_row_id.not_in(kept))
            result = db.execute(query.values(removed_at=now))
            state.count("removed_rows", int(getattr(result, "rowcount", 0) or 0))
        elif change.kind == "catalog_deleted":
            if ids:
                result = db.execute(
                    update(model)
                    .where(
                        model.source_system == "erply",
                        model.external_id.in_(ids),
                        model.missing_since.is_(None),
                    )
                    .values(missing_since=now)
                )
                state.count("deleted", int(getattr(result, "rowcount", 0) or 0))
        elif change.kind == "catalog_missing":
            query = update(model).where(
                model.source_system == "erply", model.missing_since.is_(None)
            )
            if ids:
                query = query.where(model.external_id.not_in(ids))
            result = db.execute(query.values(missing_since=now))
            state.count("missing", int(getattr(result, "rowcount", 0) or 0))
        else:
            raise ValueError(change.kind)
    db.execute(delete(PendingChange).where(PendingChange.sync_run_id == state.run_id))
    record = db.get(SyncRun, state.run_id)
    assert record is not None
    record.counts = dict(state.counts)


def _rewind(cursor: dict[str, Any]) -> dict[str, Any]:
    """Undo the resumable progress whose conclusions were dropped with its failed run:
    ``flag:<key>`` removes a step flag, ``window:<key>:<i>`` reads windows again from ``i``,
    ``list:<key>:<value>`` takes an item off a list of done items."""
    for unit in cursor.pop("concluded", []):
        kind, _, rest = str(unit).partition(":")
        if kind == "flag":
            cursor.pop(rest, None)
        elif kind == "window":
            key, _, index = rest.rpartition(":")
            cursor[f"{key}:window"] = min(int(cursor.get(f"{key}:window", 0)), int(index))
        elif kind == "list":
            key, _, value = rest.rpartition(":")
            cursor[key] = [item for item in cursor.get(key, []) if item != value]
    return cursor
