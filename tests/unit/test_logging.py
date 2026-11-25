"""SafeFormatter never renders arguments, exception text or unknown fields (SECURITY §11.2)."""

import json
import logging

from app.core.logging import SafeFormatter

SECRET = "hunter2-very-secret"
PERSON = "Jane Doe, jane@example.com"


def render(record: logging.LogRecord) -> dict[str, object]:
    return dict(json.loads(SafeFormatter().format(record)))


def make_record(msg: str, args: tuple[object, ...] = (), **extra: object) -> logging.LogRecord:
    record = logging.LogRecord("kts.test", logging.INFO, __file__, 1, msg, args, None)
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_arguments_are_never_interpolated() -> None:
    line = SafeFormatter().format(make_record("user.login %s", (SECRET,)))
    assert SECRET not in line
    assert json.loads(line)["event"] == "user.login %s"


def test_only_whitelisted_technical_fields_pass() -> None:
    payload = render(
        make_record("job.failed", job_id=7, error_code="E1000", email=PERSON, password=SECRET)
    )
    assert payload["job_id"] == 7
    assert payload["error_code"] == "E1000"
    assert "email" not in payload and "password" not in payload
    assert payload["dropped_fields"] == 2


def test_whitelisted_field_with_complex_value_is_dropped() -> None:
    payload = render(make_record("job.failed", job_type={"name": PERSON}))
    assert "job_type" not in payload
    assert PERSON not in json.dumps(payload)


def test_exception_text_is_not_logged() -> None:
    try:
        raise ValueError(f"cannot parse {PERSON} with {SECRET}")
    except ValueError:
        record = logging.LogRecord(
            "kts.test",
            logging.ERROR,
            __file__,
            1,
            "import.failed",
            (),
            __import__("sys").exc_info(),
        )
    line = SafeFormatter().format(record)
    assert PERSON not in line and SECRET not in line
    payload = json.loads(line)
    assert payload["exception"] == "ValueError"
    assert payload["frames"]
