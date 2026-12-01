"""Erply Classic API client, read only (ERP-01, D-05, ARCHITECTURE §6).

- **Only reading.** A request outside ``ALLOWED_REQUESTS`` (all ``get*``) is refused before
  anything is sent (E3009, acceptance E07). Writing to Erply is therefore impossible whatever
  the rights of the account (D-59).
- **Session.** ``verifyUser`` on the account's own host gives a session key and its length; the
  key lives only in this object and is renewed a minute before it expires, or once when Erply
  answers with a session error (1054, 1055, 1056, 1009).
- **Failures.** Network errors, timeouts, HTTP 5xx and HTTP 429 (Erply's rate limit) are
  retried with exponential back-off; the hourly quota (1002, by default 2000 requests an hour per
  account) is not retried: the hour has to pass. Erply numbers map to E3xxx (``errors``).
- **Nothing leaks.** Exceptions carry only our code and the Erply number; never a parameter,
  a password, a session key or a server message. ``repr`` shows the account only. Request and
  response bodies are never logged (SECURITY_BASELINE §11.2).

Facts about the API (session default 3600 s, at most 86400; quota 2000 an hour; error numbers)
are from learn-api.erply.com, read 30.11.2026.
"""

import http.client
import json
import logging
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from decimal import Decimal
from typing import Any, Final
from urllib.parse import urlencode

from app.core.credentials.service import Credentials
from app.core.errors import AppError
from app.integrations.erply.errors import ERPLY_CODES, SESSION_CODES, ErplyError

logger = logging.getLogger(__name__)

ALLOWED_REQUESTS: Final = frozenset(
    {
        "getAllowedWarehouses",
        "getWarehouses",
        "getBrands",
        "getProductGroups",
        "getProductCategories",
        "getProducts",
        "getProductStock",
        "getSalesDocuments",
        "getPurchaseDocuments",
        "getSuppliers",
        # The log of deleted items: the documented way to see deletions (data-syncing page).
        "getUserOperationsLog",
    }
)
TIMEOUT_SECONDS: Final = 30.0
SESSION_SECONDS: Final = 3600
RENEW_BEFORE_SECONDS: Final = 60
RETRIES: Final = 3
BACKOFF_SECONDS: Final = 2.0


class TransportFailed(Exception):
    """The request did not get an HTTP answer (network, TLS, timeout)."""


# (url, form body, timeout) -> (HTTP status, body). Tests pass a fake.
Transport = Callable[[str, bytes, float], tuple[int, bytes]]


def urllib_transport(url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
    request = urllib.request.Request(  # noqa: S310  # https only, see ErplyClient.url
        url,
        data=body,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    context = ssl.create_default_context()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:  # noqa: S310
            return int(response.status), response.read()
    except urllib.error.HTTPError as exc:
        return int(exc.code), b""
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        # HTTPException: an answer cut off while read (IncompleteRead, met on the first real
        # account) or a broken status line - a network failure, retried like the others.
        # The exception text may name the host or hold the partial body; only its class is kept.
        raise TransportFailed(type(exc).__name__) from None


class ErplyClient:
    def __init__(
        self,
        credentials: Credentials,
        transport: Transport = urllib_transport,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        before_request: Callable[[], None] | None = None,
        retries: int = RETRIES,
        backoff: float = BACKOFF_SECONDS,
    ) -> None:
        account = credentials.account.strip()
        # The Classic API lives on the account's own host: the account number is digits only.
        if not account.isascii() or not account.isdigit() or len(account) > 6:
            raise AppError(ErplyError.ACCOUNT_FORMAT)
        self._credentials = Credentials(account, credentials.username, credentials.password)
        self.url = f"https://{account}.erply.com/api/"
        self._transport = transport
        self._clock = clock
        self._sleep = sleep
        self._before_request = before_request
        self._retries = retries
        self._backoff = backoff
        self._session_key: str | None = None
        self._session_until = 0.0
        self.requests_sent = 0

    def __repr__(self) -> str:
        return f"ErplyClient(account={self._credentials.account!r})"

    @property
    def account(self) -> str:
        return self._credentials.account

    # --- transport

    def _send(self, parameters: Mapping[str, Any]) -> dict[str, Any]:
        """One request with retries; the decoded answer, whatever its Erply status."""
        body = urlencode(
            {"clientCode": self._credentials.account, "responseType": "JSON", **parameters}
        ).encode("utf-8")
        attempt = 0
        while True:
            if self._before_request is not None:
                self._before_request()
            self.requests_sent += 1
            try:
                status, raw = self._transport(self.url, body, TIMEOUT_SECONDS)
            except TransportFailed:
                status, raw = 0, b""
            if status == 200:
                return self._decode(raw)
            retryable = status == 0 or status == 429 or status >= 500
            if not retryable or attempt >= self._retries:
                logger.warning("erply.request_failed", extra={"http_status": status})
                raise AppError(
                    ErplyError.QUOTA_EXCEEDED if status == 429 else ErplyError.UNREACHABLE
                )
            self._sleep(self._backoff * (2**attempt))
            attempt += 1

    @staticmethod
    def _decode(raw: bytes) -> dict[str, Any]:
        try:
            # Numbers become Decimal, never float: quantities and prices stay exact (D-10).
            decoded = json.loads(raw.decode("utf-8"), parse_float=Decimal)
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AppError(ErplyError.UNREACHABLE) from None
        if not isinstance(decoded, dict) or not isinstance(decoded.get("status"), dict):
            raise AppError(ErplyError.UNREACHABLE)
        return decoded

    @staticmethod
    def _error_number(answer: Mapping[str, Any]) -> int | None:
        status = answer["status"]
        if status.get("responseStatus") == "ok":
            return None
        try:
            return int(status.get("errorCode"))
        except (TypeError, ValueError):
            return -1

    @staticmethod
    def _fail(number: int) -> AppError:
        code = ERPLY_CODES.get(number)
        if code is None:
            return AppError(ErplyError.ERPLY_ERROR, erply_code=number)
        return AppError(code, erply_code=number)

    # --- session

    def verify(self) -> None:
        """Sign in; a new session key replaces the old one."""
        answer = self._send(
            {
                "request": "verifyUser",
                "username": self._credentials.username,
                "password": self._credentials.password,
                "sessionLength": SESSION_SECONDS,
            }
        )
        number = self._error_number(answer)
        if number is not None:
            raise self._fail(number)
        records = answer.get("records")
        first = records[0] if isinstance(records, list) and records else None
        key = first.get("sessionKey") if isinstance(first, dict) else None
        if not isinstance(key, str) or not key:
            raise AppError(ErplyError.ERPLY_ERROR, erply_code=0)
        length = first.get("sessionLength") if isinstance(first, dict) else None
        seconds = length if isinstance(length, int) and length > 0 else SESSION_SECONDS
        self._session_key = key
        self._session_until = self._clock() + min(seconds, SESSION_SECONDS)

    def _session(self) -> str:
        if self._session_key is None or self._clock() >= self._session_until - RENEW_BEFORE_SECONDS:
            self.verify()
        assert self._session_key is not None
        return self._session_key

    # --- reading

    def read(self, request: str, **parameters: Any) -> dict[str, Any]:
        """A read request from the allow-list; the answer with ``status`` and ``records``."""
        if request not in ALLOWED_REQUESTS:
            raise AppError(ErplyError.REQUEST_NOT_ALLOWED)
        renewed = False
        while True:
            answer = self._send({"request": request, "sessionKey": self._session(), **parameters})
            number = self._error_number(answer)
            if number is None:
                return answer
            if number in SESSION_CODES and not renewed:
                self._session_key = None
                renewed = True
                continue
            raise self._fail(number)


def check_connection(
    credentials: Credentials, transport: Transport = urllib_transport
) -> ErplyError | None:
    """The connection check before credentials are saved (D-64): sign in and read the
    warehouses the user may see. None when both work; otherwise the code to show."""
    try:
        client = ErplyClient(credentials, transport, retries=1)
        client.verify()
        client.read("getAllowedWarehouses")
    except AppError as exc:
        if isinstance(exc.code, ErplyError):
            return exc.code
        raise
    return None
