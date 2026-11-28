"""The default interface language: the versioned setting ``core.default_language`` (P02).

Read at most every 30 seconds and right after a change, so the setting takes effect without a
restart and without a database read on every request. When the database is unreachable, the
last known value (initially the environment's ``KTS_DEFAULT_LANGUAGE``) is kept.

Reading the value never touches the database: pages and the asynchronous error handlers only
take the cached value. The database read happens in ``LanguageRefresh``, at the start of a
request, in the thread pool, so a slow database never stalls the event loop (health checks, other
requests). Health checks skip it entirely.
"""

import logging
import threading
import time
from typing import Final, get_args

from sqlalchemy.orm import Session, sessionmaker
from starlette.concurrency import run_in_threadpool
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import Language
from app.core.settings_store import current

REFRESH_SECONDS: Final = 30.0
KEY: Final = "core.default_language"
NO_REFRESH_PATHS: Final = frozenset({"/healthz", "/readyz"})

logger = logging.getLogger(__name__)


class DefaultLanguage:
    def __init__(self, factory: sessionmaker[Session], initial: Language) -> None:
        self.factory = factory
        self.value: Language = initial
        self.read_at = float("-inf")
        self._lock = threading.Lock()

    def invalidate(self) -> None:
        self.read_at = float("-inf")

    def due(self) -> bool:
        return time.monotonic() - self.read_at >= REFRESH_SECONDS

    def refresh_if_due(self) -> None:
        """Blocking: call from a worker thread. One caller reads, parallel ones skip."""
        if not self.due() or not self._lock.acquire(blocking=False):
            return
        try:
            if not self.due():
                return
            self.read_at = time.monotonic()
            with self.factory() as db:
                value = current(db, KEY)
            if value in get_args(Language):
                self.value = value
        except Exception as exc:
            logger.warning("language.default_unavailable", exc_info=exc)
        finally:
            self._lock.release()

    def __call__(self) -> Language:
        return self.value


class LanguageRefresh:
    """ASGI middleware: refresh the cached default language off the event loop when it is due."""

    def __init__(self, app: ASGIApp, provider: DefaultLanguage) -> None:
        self.app = app
        self.provider = provider

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] == "http"
            and scope.get("path") not in NO_REFRESH_PATHS
            and self.provider.due()
        ):
            await run_in_threadpool(self.provider.refresh_if_due)
        await self.app(scope, receive, send)
