"""The shell script, run in Node against browser stubs (ported from kts-logistics-auditor).

The server side of the page is tested in ``test_web_shell``; this runs the script itself. Node is
a developer tool, not a dependency of the application; CI installs it. Without Node the test is
skipped, and the skip is visible in the pytest summary.
"""

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = PROJECT_ROOT / "app" / "core" / "web" / "static" / "js" / "app.js"
HARNESS = PROJECT_ROOT / "tests" / "js" / "app_harness.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="Node is not installed")


def run(scenario: str) -> dict[str, Any]:
    assert NODE is not None
    finished = subprocess.run(
        [NODE, str(HARNESS), str(SCRIPT), scenario],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    result: dict[str, Any] = json.loads(finished.stdout)
    return result


@pytest.mark.parametrize(
    ("scenario", "state", "text"),
    [
        ("healthy", "ok", "OK"),
        ("failing", "down", "DOWN"),
        ("offline", "unreachable", "UNREACHABLE"),
    ],
)
def test_indicator_follows_readiness(scenario: str, state: str, text: str) -> None:
    result = run(scenario)
    assert result["requested"] == ["/readyz"]
    assert (result["state"], result["text"]) == (state, text)


def test_a_backend_that_never_answers_is_shown_as_unreachable() -> None:
    """The check gives up well before the next one is due (every 15 seconds)."""
    result = run("hanging")
    assert (result["state"], result["text"]) == ("unreachable", "UNREACHABLE")
    assert result["timers"] and all(0 < delay < 15000 for delay in result["timers"])


def test_theme_toggle_switches_and_is_remembered() -> None:
    """The button shows the icon of the theme it switches to; its words are its label."""
    result = run("healthy")
    assert (result["toggleBefore"], result["toggleLabelBefore"]) == ("☾", "TO-DARK")
    assert (result["themeAfter"], result["storedTheme"]) == (["dark", "dark"], "dark")
    assert (result["toggleAfter"], result["toggleLabelAfter"], result["toggleTitleAfter"]) == (
        "☀",
        "TO-LIGHT",
        "TO-LIGHT",
    )


def test_language_switch_stores_the_choice_and_reloads() -> None:
    result = run("healthy")
    assert result["cookie"].startswith("lang=en; path=/;")
    assert "SameSite=Lax" in result["cookie"]
    assert result["reloaded"] is True


def test_language_switch_lets_every_module_keep_its_screen_first() -> None:
    """R125: each registered keeper runs before the reload; a failing one stops neither the
    others nor the switch."""
    result = run("healthy")
    assert result["kept"] == ["before", "before"]
    assert result["reloaded"] is True
