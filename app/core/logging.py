"""Technical log that cannot carry secrets or personal data (SECURITY_BASELINE §11.2).

Ported from kts-logistics-auditor ``SafeFormatter``. Scrubbing text after the fact is not enough:
personal data and secrets reach logs through exception messages, formatting arguments and dumped
rows. This formatter therefore never renders any of them. It emits the event name (the
unformatted message template), a whitelist of technical fields, and for exceptions only the type
and the stack frames, never the exception text.

Human-readable descriptions of user actions go to the action journal (``core.audit_log``, WP2).
"""

import json
import logging
import sys
import threading
import traceback
from pathlib import Path
from types import TracebackType
from typing import Any

# The only fields that may appear in a log line. Values must be technical: identifiers, counters,
# codes. Never a cell value, a name, an address, a URL with credentials or a request body.
ALLOWED_FIELDS = frozenset(
    {
        "count",
        "duration_ms",
        "error_code",
        "job_id",
        "job_type",
        "method",
        "module",
        "path_template",
        "request_id",
        "status_code",
        "step",
        "user_id",
    }
)

_STANDARD_RECORD_KEYS = frozenset(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}


class SafeFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            # The template only: arguments are never interpolated, they may hold anything.
            "event": str(record.msg),
        }
        dropped = 0
        for key, value in vars(record).items():
            if key in _STANDARD_RECORD_KEYS:
                continue
            if key in ALLOWED_FIELDS and isinstance(value, int | str | bool | None):
                payload[key] = value
            else:
                dropped += 1
        if dropped:
            payload["dropped_fields"] = dropped
        if record.exc_info and record.exc_info[0] is not None:
            exc_type, _exc, tb = record.exc_info
            payload["exception"] = exc_type.__name__
            payload["frames"] = [
                f"{Path(frame.filename).name}:{frame.lineno} in {frame.name}"
                for frame in traceback.extract_tb(tb)
            ]
        return json.dumps(payload, ensure_ascii=False)


def _log_unhandled(
    exc_type: type[BaseException], exc: BaseException, tb: TracebackType | None
) -> None:
    """Replaces Python's default hook, which would print the exception text to stderr."""
    logging.getLogger("kts.process").critical(
        "process.unhandled_error", exc_info=(exc_type, exc, tb)
    )


def _log_unhandled_in_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_value is not None:
        _log_unhandled(args.exc_type, args.exc_value, args.exc_traceback)


def configure_logging(level: int = logging.INFO) -> None:
    """One JSON line per event on stdout; Docker collects and rotates it (ARCHITECTURE §13).

    Unhandled exceptions of the process and its threads go through the same formatter.
    """
    sys.excepthook = _log_unhandled
    threading.excepthook = _log_unhandled_in_thread
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(SafeFormatter())

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
        existing.close()
    root.addHandler(handler)
    root.setLevel(level)

    # Route the server's own loggers through the same formatter.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        server_logger = logging.getLogger(name)
        server_logger.handlers.clear()
        server_logger.propagate = True
    # Access lines would carry only their template here; keep failures only.
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
