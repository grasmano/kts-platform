"""Process-level failures are logged through SafeFormatter, never as raw exception text.

Run in child processes, so the exception hooks of pytest itself stay untouched.
"""

import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from app.worker import run_loop

PROJECT_ROOT = Path(__file__).resolve().parents[2]
# Nothing listens on port 9: the driver error would mention the host and port.
UNREACHABLE_URL = "postgresql+psycopg://nobody:pw-must-not-leak@127.0.0.1:9/none?connect_timeout=2"


def run_python(*args: str, database_url: str = UNREACHABLE_URL) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "KTS_DATABASE_URL": database_url, "PYTHONIOENCODING": "utf-8"}
    return subprocess.run(  # noqa: S603  # the running interpreter with fixed arguments
        [sys.executable, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        cwd=PROJECT_ROOT,
        env=env,
        check=False,
    )


def test_failed_migrate_exits_1_without_driver_text() -> None:
    finished = run_python("-m", "app.cli", "migrate")
    output = finished.stdout + finished.stderr
    assert finished.returncode == 1
    assert "pw-must-not-leak" not in output
    assert "port 9" not in output and "127.0.0.1" not in output
    events = [json.loads(line)["event"] for line in finished.stdout.splitlines() if line]
    assert "cli.command_failed" in events
    assert finished.stderr == ""


def test_unhandled_exception_goes_through_safe_formatter() -> None:
    code = (
        "from app.core.logging import configure_logging\n"
        "configure_logging()\n"
        "raise ValueError('jane@example.com owes 100')\n"
    )
    finished = run_python("-c", code)
    output = finished.stdout + finished.stderr
    assert finished.returncode == 1
    assert "jane@example.com" not in output
    line = json.loads(finished.stdout.strip().splitlines()[-1])
    assert (line["event"], line["exception"]) == ("process.unhandled_error", "ValueError")


class FlakyWorker:
    """Fails on start and once more later, as a database that restarts would."""

    def __init__(self, stop: threading.Event) -> None:
        self.stop = stop
        self.calls: list[str] = []
        self.run_failures = 1

    def recover_abandoned(self) -> int:
        self.calls.append("recover")
        if self.calls.count("recover") == 1:
            raise ConnectionError("database starting")
        return 0

    def run_once(self) -> bool:
        self.calls.append("run")
        if self.calls.count("run") == 2 and self.run_failures:
            self.run_failures -= 1
            raise ConnectionError("database restarting")
        if self.calls.count("run") >= 4:
            self.stop.set()
        return False


def test_worker_loop_survives_outages_and_recovers_after_them() -> None:
    stop = threading.Event()
    worker = FlakyWorker(stop)
    run_loop(worker, stop, poll_seconds=0.001)
    assert worker.calls == [
        "recover",  # fails: database not up yet
        "recover",
        "run",
        "run",  # fails: database restarts
        "recover",  # recovery again once it answers
        "run",
        "run",
    ]
