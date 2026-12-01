"""Erply synchronisation as worker jobs (D-47, D-59, ERP-07).

Job ``erply.<dataset>`` with ``{"mode": "incremental" | "full"}``. Before anything is sent the job
checks the rights mark of the working credentials (D-59): in production only ``verified``, in
development and test ``development`` or ``verified``. The scheduler checks the same; the job
checks again so that no path runs a synchronisation without the mark.

Requests go through a shared throttle: at most ``PER_MINUTE`` a minute per Erply account across
all workers (``core.rate_event``), under Erply's default quota of 2000 an hour.
"""

import time
from collections.abc import Callable
from typing import Final

from sqlalchemy.orm import Session, sessionmaker

from app.core.auth.service import reserve_action
from app.core.config import Environment
from app.core.credentials import service as credentials
from app.core.credentials.models import RightsMark
from app.core.credentials.service import Credentials
from app.core.errors import AppError, ErrorCode
from app.core.jobs import JobContext
from app.core.security.secret_box import SecretBox
from app.integrations.erply.client import ErplyClient, Transport, urllib_transport
from app.integrations.erply.errors import ErplyError
from app.integrations.erply.sync import catalog, documents, engine, stock

INTEGRATION: Final = "erply"
PER_MINUTE: Final = 30
THROTTLE_WAIT_SECONDS: Final = 2.0

DATASETS: Final[dict[str, engine.Work]] = {
    "catalog": catalog.sync_catalog,
    "stock": stock.sync_stock,
    "sales": documents.sync_sales,
    "purchases": documents.sync_purchases,
}


def rights_allowed(mark: str, environment: Environment) -> bool:
    if environment == "prod":
        return mark == RightsMark.VERIFIED.value
    return mark in {RightsMark.DEVELOPMENT.value, RightsMark.VERIFIED.value}


def ready(db: Session, environment: Environment) -> bool:
    """Whether a synchronisation may run now: credentials set and the right mark on them."""
    row = credentials.active(db, INTEGRATION)
    return row is not None and rights_allowed(row.rights_mark, environment)


def load_credentials(
    factory: sessionmaker[Session], box: SecretBox | None, environment: Environment
) -> Credentials:
    """The working credentials, checked and decrypted from one and the same version read once:
    a replacement between a check and a read cannot slip unchecked credentials in (review WP4)."""
    with factory() as db:
        row = credentials.active(db, INTEGRATION)
        if row is None:
            raise AppError(ErrorCode.INTEGRATION_NOT_SET)
        if not rights_allowed(row.rights_mark, environment):
            raise AppError(ErplyError.RIGHTS_NOT_MARKED)
        if box is None:
            raise AppError(ErrorCode.SECRET_KEY_UNAVAILABLE)
        assert row.secret_enc is not None and row.key_id is not None
        return Credentials(row.account, row.username, box.decrypt(row.secret_enc, row.key_id))


def throttle(
    factory: sessionmaker[Session], account: str, sleep: Callable[[float], None] = time.sleep
) -> Callable[[], None]:
    def wait_for_slot() -> None:
        while not reserve_action(factory, "erply", account, PER_MINUTE):
            sleep(THROTTLE_WAIT_SECONDS)

    return wait_for_slot


def make_handler(
    dataset: str,
    box: SecretBox | None,
    environment: Environment,
    transport: Transport = urllib_transport,
    sleep: Callable[[float], None] = time.sleep,
) -> Callable[[JobContext], None]:
    work = DATASETS[dataset]

    def handler(context: JobContext) -> None:
        mode = str(context.params.get("mode", "incremental"))
        context.set_step("credentials")
        # The job's own session stays unused until the worker marks the job done: the whole
        # run works through short transactions of its own, so nothing sits idle in a
        # transaction while Erply is waited on (review WP4).
        factory = sessionmaker(bind=context.session.get_bind(), expire_on_commit=False)
        try:
            working = load_credentials(factory, box, environment)
        except AppError as exc:
            engine.record_failure(factory, dataset, exc.code.value)
            raise
        client = ErplyClient(
            working,
            transport,
            sleep=sleep,
            before_request=throttle(factory, working.account, sleep),
        )
        context.set_step(dataset)
        options = {k: v for k, v in context.params.items() if k != "mode"}
        engine.run(factory, client, dataset, mode, work, options)

    return handler
