"""Contract tests of the Erply client on synthetic answers (ERP-01, E07, S11, D-64).

The answers follow the shape documented at learn-api.erply.com: a ``status`` block with
``responseStatus`` and ``errorCode``, and ``records``. No real account, user or data.
"""

import json
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import pytest

from app.core.credentials.service import Credentials
from app.core.errors import AppError
from app.integrations.erply.client import (
    ALLOWED_REQUESTS,
    ErplyClient,
    TransportFailed,
    check_connection,
)
from app.integrations.erply.errors import ErplyError

PASSWORD = "Synthetic-Pass-123"  # gitleaks:allow  # synthetic, not a credential
SESSION = "synthetic-session-key-abc"
CREDENTIALS = Credentials("123456", "api-reader", PASSWORD)


def ok(records: list[dict[str, Any]] | None = None) -> tuple[int, bytes]:
    body = {"status": {"responseStatus": "ok", "errorCode": 0}, "records": records or []}
    return 200, json.dumps(body).encode()


def error(number: int) -> tuple[int, bytes]:
    body = {"status": {"responseStatus": "error", "errorCode": number}, "records": None}
    return 200, json.dumps(body).encode()


def signed_in(length: int = 3600) -> tuple[int, bytes]:
    return ok([{"sessionKey": SESSION, "sessionLength": length, "userName": "api-reader"}])


class FakeErply:
    """Answers in turn; records what was sent."""

    def __init__(self, *answers: tuple[int, bytes] | Exception) -> None:
        self.answers = list(answers)
        self.sent: list[dict[str, str]] = []
        self.urls: list[str] = []

    def __call__(self, url: str, body: bytes, timeout: float) -> tuple[int, bytes]:
        self.urls.append(url)
        self.sent.append({k: v[0] for k, v in parse_qs(body.decode()).items()})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def requests(self) -> list[str]:
        return [item["request"] for item in self.sent]


def client(fake: FakeErply, clock: Callable[[], float] = lambda: 0.0) -> ErplyClient:
    return ErplyClient(CREDENTIALS, fake, clock=clock, sleep=lambda _s: None)


def test_every_allowed_request_reads_and_nothing_else_can_be_sent() -> None:
    assert all(name.startswith("get") for name in ALLOWED_REQUESTS)
    fake = FakeErply(signed_in(), ok([{"warehouseID": 1}]))
    erply = client(fake)
    assert erply.read("getWarehouses")["records"] == [{"warehouseID": 1}]
    for forbidden in ("saveProduct", "deleteSalesDocument", "savePurchaseDocument", "switchUser"):
        with pytest.raises(AppError) as refused:
            erply.read(forbidden)
        assert refused.value.code == ErplyError.REQUEST_NOT_ALLOWED
    assert fake.requests() == ["verifyUser", "getWarehouses"]


def test_sign_in_goes_to_the_account_host_and_the_session_key_is_reused() -> None:
    fake = FakeErply(signed_in(), ok(), ok())
    erply = client(fake)
    erply.read("getProducts", recordsOnPage=100, pageNo=1)
    erply.read("getProducts", recordsOnPage=100, pageNo=2)
    assert set(fake.urls) == {"https://123456.erply.com/api/"}
    sign_in, first, second = fake.sent
    assert sign_in == {
        "clientCode": "123456",
        "responseType": "JSON",
        "request": "verifyUser",
        "username": "api-reader",
        "password": PASSWORD,
        "sessionLength": "3600",
    }
    assert first["sessionKey"] == SESSION and "password" not in first
    assert (first["pageNo"], second["pageNo"]) == ("1", "2")


def test_the_session_is_renewed_before_it_expires_and_after_a_session_error() -> None:
    now = [0.0]
    fake = FakeErply(signed_in(600), ok(), signed_in(), ok(), error(1054), signed_in(), ok())
    erply = client(fake, clock=lambda: now[0])
    erply.read("getBrands")
    now[0] = 600 - 30  # within the last minute: sign in again first
    erply.read("getBrands")
    erply.read("getBrands")  # expired on Erply's side: one new sign-in, then the request again
    assert fake.requests() == [
        "verifyUser",
        "getBrands",
        "verifyUser",
        "getBrands",
        "getBrands",
        "verifyUser",
        "getBrands",
    ]


def test_a_second_session_error_in_a_row_is_not_retried_forever() -> None:
    fake = FakeErply(signed_in(), error(1055), signed_in(), error(1055))
    with pytest.raises(AppError) as failed:
        client(fake).read("getBrands")
    assert failed.value.code == ErplyError.ERPLY_ERROR
    assert failed.value.params == {"erply_code": 1055}


def test_network_failures_and_server_errors_are_retried_with_back_off() -> None:
    waits: list[float] = []
    fake = FakeErply(TransportFailed("URLError"), (502, b""), (429, b""), signed_in(), ok())
    erply = ErplyClient(CREDENTIALS, fake, sleep=waits.append, backoff=2.0)
    erply.read("getProductStock", warehouseID=1)
    assert waits == [2.0, 4.0, 8.0]
    assert erply.requests_sent == 5


def test_retries_end_with_a_code_and_the_hourly_quota_is_not_retried() -> None:
    fake = FakeErply(*([(503, b"")] * 4))
    with pytest.raises(AppError) as down:
        client(fake).verify()
    assert down.value.code == ErplyError.UNREACHABLE and len(fake.sent) == 4
    quota = FakeErply(signed_in(), error(1002))
    with pytest.raises(AppError) as spent:
        client(quota).read("getProducts")
    assert spent.value.code == ErplyError.QUOTA_EXCEEDED and len(quota.sent) == 2
    garbled = FakeErply((200, b"<html>maintenance</html>"))
    with pytest.raises(AppError) as unreadable:
        client(garbled).verify()
    assert unreadable.value.code == ErplyError.UNREACHABLE


@pytest.mark.parametrize(
    ("number", "code"),
    [
        (1050, ErplyError.LOGIN_FAILED),
        (1051, ErplyError.LOGIN_FAILED),
        (1052, ErplyError.USER_BLOCKED),
        (1001, ErplyError.ACCOUNT_NOT_FOUND),
        (1065, ErplyError.NO_API_ACCESS),
        (1060, ErplyError.NO_RIGHTS),
        (1064, ErplyError.NO_RIGHTS),
        (9999, ErplyError.ERPLY_ERROR),
    ],
)
def test_erply_error_numbers_become_our_codes(number: int, code: ErplyError) -> None:
    assert check_connection(CREDENTIALS, FakeErply(error(number))) == code


def test_the_connection_check_signs_in_and_reads_the_allowed_warehouses() -> None:
    fake = FakeErply(signed_in(), ok([{"warehouseID": 1}]))
    assert check_connection(CREDENTIALS, fake) is None
    assert fake.requests() == ["verifyUser", "getAllowedWarehouses"]
    no_rights = FakeErply(signed_in(), error(1060))
    assert check_connection(CREDENTIALS, no_rights) == ErplyError.NO_RIGHTS


@pytest.mark.parametrize("account", ["", "abc", "1234567", "12 34", "１２３", "1.erply.com/x"])
def test_an_account_that_is_not_an_account_number_is_refused_before_sending(account: str) -> None:
    fake = FakeErply()
    assert check_connection(Credentials(account, "u", "p"), fake) == ErplyError.ACCOUNT_FORMAT
    assert fake.sent == []


def test_no_secret_reaches_errors_repr_or_the_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    fake = FakeErply(signed_in(), (500, b""), (500, b""), (500, b""), (500, b""))
    erply = client(fake)
    with pytest.raises(AppError) as failed:
        erply.read("getProducts")
    texts = [str(failed.value), repr(failed.value.params), repr(erply), caplog.text]
    for text in texts:
        assert PASSWORD not in text and SESSION not in text and "api-reader" not in text


def test_an_answer_cut_off_while_read_is_a_network_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Met on the first real account: Erply closed a chunked answer midway. Retried like any
    network failure; neither the partial body nor the host reaches the error."""
    import http.client
    import urllib.request

    from app.integrations.erply import client as client_module

    class CutOff:
        status = 200

        def __enter__(self) -> "CutOff":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            raise http.client.IncompleteRead(b'{"secret-part": 1', 4096)

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: CutOff())
    with pytest.raises(TransportFailed) as failed:
        client_module.urllib_transport("https://123456.erply.com/api/", b"", 1.0)
    assert str(failed.value) == "IncompleteRead"
